// uPlot wrapper in the house style: sunken white plot, 1 px lines, VGA colours, dotted grid, stippled bands.

import uPlot from '../vendor/uplot/uPlot.esm.js';

export const VGA = {
  black: '#000000', maroon: '#800000', green: '#008000', olive: '#808000',
  navy: '#000080', purple: '#800080', teal: '#008080', silver: '#c0c0c0',
  gray: '#808080', red: '#ff0000', lime: '#00ff00', yellow: '#ffff00',
  blue: '#0000ff', fuchsia: '#ff00ff', aqua: '#00ffff', white: '#ffffff',
};

// Series colours in order; the light VGA colours are left out because they vanish on white.
export const PALETTE = [VGA.navy, VGA.maroon, VGA.teal, VGA.green, VGA.purple, VGA.olive, VGA.blue, VGA.red, VGA.gray, VGA.black];

const FONT_PX = 11;
export const FONT_FAMILY = '"Pixelated MS Sans Serif", Arial';

// Fill pattern for a confidence band: a 2x2 checker for 68 %, sparse dots for 95 %. Built in device pixels so
// each dot is one CSS pixel at any zoom. Bands nest cleanly because the 95 % dots sit on checker squares.
export function stipple(color, level = 68, k = 1) {
  const r = Math.max(1, Math.round(uPlot.pxRatio)) * k;
  const n = level >= 90 ? 4 : 2;
  const c = document.createElement('canvas');
  c.width = c.height = n * r;
  const g = c.getContext('2d');
  g.fillStyle = color;
  g.fillRect(0, 0, r, r);
  g.fillRect((n / 2) * r, (n / 2) * r, r, r);
  return g.createPattern(c, 'repeat');
}

// Fill pattern for a marked stretch of x: a one-pixel diagonal hatch, like a Windows hatch brush.
export function hatch(color, k = 1) {
  const r = Math.max(1, Math.round(uPlot.pxRatio)) * k;
  const n = 6;
  const c = document.createElement('canvas');
  c.width = c.height = n * r;
  const g = c.getContext('2d');
  g.fillStyle = color;
  for (let i = 0; i < n; i++) g.fillRect(i * r, (n - 1 - i) * r, r, r);
  return g.createPattern(c, 'repeat');
}

/*
 * chart(el, opts) draws into el and returns {u, setData, setCursor, clearSelect, resize, destroy}.
 *
 * opts.series:   [{label, color, width = 1, step: false | 'after' | 'before', dash, fill, line = true, spanGaps, tip, notes}]
 *                data[i + 1] belongs to series[i]; data[0] is x. line: false draws nothing (band edges,
 *                whisker ends). tip: false leaves a series out of the cursor tooltip (a reference line).
 *                notes: a string per x, shown in the tooltip on a line under the series' value.
 * opts.bands:    [{lower, upper, level: 68 | 95, color, of}]  data indices of the edges; filled with a stipple.
 *                of: the data index of the series the band surrounds, whose cursor value then carries the interval.
 * opts.whiskers: [{mid, lo, hi, color}]  data indices; an I-beam from lo to hi and a square at mid per x.
 * opts.spans:    [[x0, x1, color = gray], ...]  stretches of x hatched behind the series, edged in their colour.
 * opts.ribbon:   [[x0, x1, color, thin], ...]  stretches of x marked by a bar along the bottom of the plot (a surface),
 *                half as tall where thin.
 * opts.x / y:    {label, format}; x.time for unix-second x values; log for a log axis; range [min, max];
 *                y.invert to put small values at the top, x.invert at the right; ticks [[value, label], ...] for
 *                fixed ticks;
 *                x.bare: grid and ticks without values, for a chart stacked over another with the same x.
 *                y.minTicks: for a short plot, at least this many round ticks spanning the data (as many as fit
 *                12 px apart), with the y range snapped to the outer two.
 *                y.join (with y.range): a value outside the range is left out of its line, which joins over it
 *                instead of running off the plot; the tooltip still reads it. A null still breaks the line.
 *                format is the server's hint for printing a value at the cursor (see fmtValue); a series may
 *                carry its own.
 * opts.height:   px; omitted means fill el's height.
 * opts.scale:    draw k times the usual size: fonts, lines, gaps and ticks (for an image at a higher resolution
 *                than the screen's; the chart's box is then k times larger too).
 * opts.group:    charts with the same group share a cursor and selection.
 * opts.onCursor(x | null, idx | null)   user moved the cursor (not called for setCursor()).
 * opts.onSelect(x0, x1) | onSelect(null) user dragged a range on x, or cleared it with a double-click (zoomable
 *                charts; a plain click leaves it).
 * opts.onPick(idx, k)   a click (not a drag) on the plot: the x index and the data index of the series with notes
 *                       whose value there is nearest the pointer.
 * opts.zoom:     a drag zooms x to the dragged span (with onSelect, the drag selects and zoomTo() zooms);
 *                a double-click restores the full range. Charts of one group zoom together.
 * opts.onZoom(x0, x1) | onZoom(null) the x range changed by zooming, or went back to the full range.
 *
 * A tooltip beside the cursor shows x and each series' value there; charts of a group each show their own.
 */
export function chart(el, opts = {}) {
  const { series = [], bands = [], whiskers = [], x = {}, y = {}, group = null, onCursor, onSelect } = opts;
  const zoom = !!opts.zoom;
  const k = opts.scale || 1;
  const font = `${FONT_PX * k}px ${FONT_FAMILY}`;
  el.classList.add('chart');
  const formats = { x: x.format, y: y.format };
  const tip = h('div', { class: 'chart-tip' }, '');
  tip.hidden = true;

  const colors = series.map((s, i) => s.color || PALETTE[i % PALETTE.length]);
  const uSeries = [{ label: x.label || 'x' }];
  series.forEach((s, i) => {
    const color = colors[i];
    uSeries.push({
      label: s.label || `series ${i + 1}`,
      stroke: color,
      width: s.line === false ? 0 : (s.width ?? 1) * k,
      fill: s.fill,
      dash: s.dash?.map((v) => v * k),
      paths: s.step ? uPlot.paths.stepped({ align: s.step === 'before' ? -1 : 1 }) : undefined,
      spanGaps: !!s.spanGaps,
      points: { show: false },
      show: true,
    });
  });

  const axis = (label, side) => ({
    label, side, font, labelFont: font, stroke: '#000', gap: 4 * k, labelGap: 2 * k, labelSize: label ? 14 * k : 0,
    size: (side === 3 ? 52 : x.bare ? 5 : x.time ? 40 : 28) * k, // time ticks carry a second line (the year)
    space: (side === 3 ? 30 : 50) * k, // uPlot's own, scaled
    grid: { stroke: VGA.gray, width: k, dash: [k, 3 * k] },
    ticks: { stroke: '#000', width: k, size: 4 * k },
    ...(side === 2 && x.bare ? { values: (u, splits) => splits.map(() => '') } : {}),
  });

  const spans = opts.spans || [];
  let ribbon = opts.ribbon || [];
  const spanFills = new Map(); // colour -> hatch pattern
  let quiet = false; // set while the cursor is moved from code, so onCursor only reports the user's moves
  let selected = false;
  let dragging = false; // a drag started on this chart (not one synced from another)
  let zoomed = null; // [x0, x1] while zoomed
  let u = null;

  const uOpts = {
    width: el.clientWidth || 300,
    height: opts.height || Math.max(40, el.clientHeight || 150),
    pxAlign: 1,
    legend: { show: false },
    padding: [8 * k, 10 * k, 0, 0],
    scales: {
      // whisker charts plot discrete points, which need room at both ends
      // a zoom is taken as given; otherwise the server's fixed range, or room for whiskers at both ends
      x: { time: !!x.time, distr: x.log ? 3 : 1, range: x.range || whiskers.length ? (uu, min, max) => (zoomed ? [min, max] : x.range || padRange(uu, min, max)) : undefined },
      y: { distr: y.log ? 3 : 1, range: y.range },
    },
    axes: [axis(x.label, 2), axis(y.label, 3)],
    series: uSeries,
    bands: bands.map((b) => ({ series: [b.upper, b.lower], fill: stipple(b.color || VGA.navy, b.level, k) })),
    cursor: {
      y: false,
      points: { show: false },
      sync: group ? { key: group, setSeries: false } : undefined,
      drag: { x: !!onSelect || zoom, y: false, setScale: false },
    },
    select: { show: !!onSelect || zoom },
    hooks: {
      drawClear: [(u) => {
        const b = u.bbox;
        u.ctx.fillStyle = '#fff';
        u.ctx.fillRect(b.left, b.top, b.width, b.height);
        if (spans.length) drawSpans(u, spans, (c) => spanFills.get(c) || spanFills.set(c, hatch(c, k)).get(c), k);
      }],
      draw: [(u) => {
        drawWhiskers(u, whiskers, colors, k);
        drawRibbon(u, ribbon, k);
        drawBevel(u, k);
      }],
      setCursor: [(u) => {
        showTip(u.cursor.idx);
        if (quiet || !onCursor) return;
        const i = u.cursor.idx;
        onCursor(i == null ? null : u.data[0][i], i ?? null);
      }],
      setSelect: [(u) => {
        // only the chart dragged on acts; a synced chart sees the same selection
        if (!dragging || u.select.width < 1) return;
        const a = u.posToVal(u.select.left, 'x');
        const b = u.posToVal(u.select.left + u.select.width, 'x');
        if (onSelect) {
          selected = true;
          onSelect(Math.min(a, b), Math.max(a, b));
        } else if (zoom) {
          u.setSelect({ left: 0, top: 0, width: 0, height: 0 }, false);
          zoomGroup(Math.min(a, b), Math.max(a, b));
        }
      }],
    },
  };

  if (y.invert) uOpts.scales.y.dir = -1;
  if (x.invert) uOpts.scales.x.dir = -1;
  // fixed [[value, label], ...] ticks, e.g. paces labelled m:ss; ones that would collide are skipped
  const fixedTicks = (axis, ticks, key, gap) => {
    axis.splits = (u, i, min, max) => {
      const out = [];
      let last = null;
      for (const [v] of ticks) {
        if (v < min || v > max) continue;
        const pos = u.valToPos(v, key);
        if (last == null || Math.abs(pos - last) >= gap) out.push(v), (last = pos);
      }
      return out;
    };
    axis.values = (u, splits) => splits.map((v) => ticks.find((t) => t[0] === v)?.[1] ?? '');
    axis.filter = (u, splits) => splits; // a log axis would otherwise keep only its own round values
  };
  if (y.ticks) fixedTicks(uOpts.axes[1], y.ticks, 'y', 13 * k);
  else if (y.minTicks && !y.log && !y.range) {
    let ticks = [];
    const plotHeight = () => (u?.bbox?.height ? u.bbox.height / uPlot.pxRatio : (opts.height || el.clientHeight) - 13 * k);
    uOpts.scales.y.range = (uu, min, max) => {
      ticks = roundTicks(min, max, y.minTicks, Math.floor(plotHeight() / (12 * k)) + 1);
      return [ticks[0].v, ticks[ticks.length - 1].v];
    };
    uOpts.axes[1].splits = () => ticks.map((t) => t.v);
    uOpts.axes[1].values = () => ticks.map((t) => t.label);
    uOpts.axes[1].filter = (u, splits) => splits;
  }
  if (x.ticks) fixedTicks(uOpts.axes[0], x.ticks, 'x', 36 * k);

  // ---- cursor tooltip: one line for x, then one per series, a banded series with its interval ----
  const bandEdges = new Set(bands.flatMap((b) => [b.lower, b.upper]));
  const bandsOf = (k) => bands.filter((b) => b.of === k).sort((a, b) => a.level - b.level);
  let pointer = false; // a mouse or pen is on this chart (not a finger, nor another chart of its group)
  function showTip(i) {
    const xs = u?.data?.[0];
    if (i == null || !xs || xs[i] == null || u.cursor.left < 0) {
      tip.hidden = true;
      return;
    }
    const lines = [fmtValue(xs[i], formats.x, x.time)];
    series.forEach((sr, k) => {
      if (bandEdges.has(k + 1) || sr.tip === false) return;
      const f = sr.format || formats.y;
      let label = series.length > 1 || !y.label ? sr.label : null;
      // "Speed, mph" over a value in mph: the unit once, after the value
      if (label && f?.unit && label.endsWith(`, ${f.unit}`)) label = label.slice(0, -(f.unit.length + 2));
      const data = shown || u.data;
      let v = fmtValue(data[k + 1]?.[i], f);
      const own = bandsOf(k + 1);
      const ranges = own.map((b) => {
        const lo = data[b.lower]?.[i], hi = data[b.upper]?.[i];
        if (lo == null || hi == null || !Number.isFinite(lo) || !Number.isFinite(hi)) return null;
        const r = `${fmtValue(Math.min(lo, hi), f, false, true)}–${fmtValue(Math.max(lo, hi), f, false, true)}`;
        return own.length > 1 ? `${b.level} %: ${r}` : r;
      }).filter(Boolean);
      // a band drawn in two pieces repeats the interval where they meet
      if (ranges.length) v += ` (${[...new Set(ranges)].join(', ')})`;
      lines.push(label ? `${label} ${v}` : v);
      if (sr.notes?.[i]) lines.push(`  ${sr.notes[i]}`);
    });
    tip.textContent = lines.join('\n');
    tip.hidden = false;
    placeTip();
  }
  // Beside the cursor, flipping sides near the plot's edges; level with the pointer on the chart it is on,
  // at the top of the others.
  function placeTip() {
    const W = u.over.clientWidth, H = u.over.clientHeight;
    const tw = tip.offsetWidth, th = tip.offsetHeight;
    const cx = u.cursor.left, gap = 10;
    let left = cx + gap;
    if (left + tw > W) left = cx - gap - tw >= 0 ? cx - gap - tw : W - cx > cx ? W - tw : 0;
    const top = pointer ? Math.max(0, Math.min(H - th, u.cursor.top - th / 2)) : 2;
    tip.style.transform = `translate(${Math.round(left)}px, ${Math.round(top)}px)`;
  }

  // y.join: uPlot joins over undefined and breaks at null, so values off the axis become undefined
  let shown = null; // the data as given, for the tooltip, when some of it is not drawn
  const drawable = (data) => {
    if (!y.join || !y.range || !data) return (shown = null), data;
    const [lo, hi] = y.range;
    shown = data;
    return data.map((col, k) => (k && col ? col.map((v) => (v != null && (v < lo || v > hi) ? undefined : v)) : col));
  };
  u = new uPlot(uOpts, drawable(opts.data || [[], ...series.map(() => [])]), el);
  u.over.append(tip);
  u.over.addEventListener('pointerenter', (ev) => (pointer = ev.pointerType !== 'touch'));
  u.over.addEventListener('pointerleave', () => (pointer = false));

  // ---- zoom ----
  // uPlot reports a selection after the mouseup, possibly a frame later, so "this chart was pressed last" is
  // tracked from mousedown to the next mousedown anywhere
  const pressed = (ev) => (dragging = u.over.contains(ev.target));
  document.addEventListener('mousedown', pressed, true);
  function fullRange() {
    if (x.range) return x.range;
    const xs = u.data[0] || [];
    let lo = null, hi = null;
    for (const v of xs) if (v != null) { lo = lo == null ? v : Math.min(lo, v); hi = hi == null ? v : Math.max(hi, v); }
    return lo == null ? null : [lo, hi]; // whisker charts pad it in their range function
  }
  function applyZoom(range) {
    zoomed = range;
    const r = range || fullRange();
    if (r && r[1] > r[0]) u.setScale('x', { min: r[0], max: r[1] });
    opts.onZoom?.(range ? range[0] : null, range ? range[1] : null);
  }
  const self = { applyZoom };
  const members = group ? GROUPS.get(group) || GROUPS.set(group, { charts: new Set(), range: null }).get(group) : null;
  if (members && zoom) members.charts.add(self);
  function zoomGroup(x0, x1) {
    const range = x0 == null ? null : [x0, x1];
    if (!members) return applyZoom(range);
    members.range = range;
    for (const c of members.charts) c.applyZoom(range);
  }
  if (zoom) {
    u.over.addEventListener('dblclick', () => zoomGroup(null));
    if (members?.range) applyZoom(members.range); // joining a zoomed group
  }

  // After a press, clears the selection if uPlot's select box is empty by then. A plain click leaves the box in
  // place, so in practice a double-click on a zoomable chart is what clears it. uPlot handles mouseup on the
  // document, so check afterwards.
  if (onSelect) {
    u.over.addEventListener('mousedown', () => {
      document.addEventListener('mouseup', () => setTimeout(() => {
        if (selected && u.select.width < 1) {
          selected = false;
          onSelect(null);
        }
      }), { once: true });
    });
  }

  // A click that did not drag picks the series with notes nearest the pointer at the cursor's x.
  if (opts.onPick) {
    let down = null;
    u.over.addEventListener('mousedown', (ev) => (down = [ev.clientX, ev.clientY]));
    u.over.addEventListener('click', (ev) => {
      if (!down || Math.abs(ev.clientX - down[0]) > 3 || Math.abs(ev.clientY - down[1]) > 3) return;
      const i = u.cursor.idx;
      if (i == null) return;
      let best = null, dist = Infinity;
      series.forEach((sr, k) => {
        const v = u.data[k + 1]?.[i];
        if (!sr.notes || v == null || !Number.isFinite(v)) return;
        const d = Math.abs(u.valToPos(v, 'y') - u.cursor.top);
        if (d < dist) (best = k + 1), (dist = d);
      });
      if (best != null) opts.onPick(i, best);
    });
  }

  // Touch scrubbing: a horizontal finger drag moves the cursor; vertical drags still scroll the page.
  // The tooltip then sits at the top of the plot, clear of the finger.
  const scrub = (ev) => {
    const t = ev.touches[0];
    if (!t) return;
    const r = u.over.getBoundingClientRect();
    u.setCursor({ left: Math.max(0, Math.min(r.width, t.clientX - r.left)), top: r.height / 2 }, true, true);
  };
  u.over.addEventListener('touchstart', scrub, { passive: true });
  u.over.addEventListener('touchmove', scrub, { passive: true });

  let lastW = 0;
  let lastH = 0;
  const resize = () => {
    const w = el.clientWidth;
    const hgt = opts.height || el.clientHeight;
    if (w > 0 && hgt > 0 && (w !== lastW || hgt !== lastH)) {
      lastW = w;
      lastH = hgt;
      u.setSize({ width: w, height: hgt });
    }
  };
  const ro = new ResizeObserver(() => requestAnimationFrame(resize));
  ro.observe(el);
  document.fonts?.ready.then(() => u.redraw(false, true)); // axis sizes depend on the web font's metrics

  const handle = {
    u,
    setData(data, resetScales = true) {
      u.setData(drawable(data), resetScales);
      if (resetScales && zoomed) applyZoom(zoomed); // new data keeps the zoom; resetZoom() to drop it
    },
    // The server's format hints for the tooltip, for charts whose data (and so units) arrive later.
    setFormat({ x: fx, y: fy } = {}) {
      if (fx) formats.x = fx;
      if (fy) formats.y = fy;
    },
    // Zoom x to [x0, x1] (with the group), or back to the full range with null.
    zoomTo(x0, x1) {
      zoomGroup(x0, x1);
    },
    resetZoom() {
      zoomGroup(null);
    },
    xRange() {
      return [u.scales.x.min, u.scales.x.max];
    },
    spans: () => spans,
    ribbon: () => ribbon,
    // Replace the ribbon (opts.ribbon), e.g. for a chart whose data change under it.
    setRibbon(r) {
      ribbon = r || [];
      u.redraw(false);
    },
    tip,
    // Move the cursor to the data point nearest x, or hide it with null.
    setCursor(xv) {
      quiet = true;
      try {
        if (xv == null || !u.data[0]?.length) u.setCursor({ left: -10, top: -10 }, true, true);
        else u.setCursor({ left: u.valToPos(u.data[0][u.valToIdx(xv)], 'x'), top: u.over.clientHeight / 2 }, true, true);
      } finally {
        quiet = false;
      }
    },
    clearSelect() {
      selected = false;
      u.setSelect({ left: 0, top: 0, width: 0, height: 0 }, false);
    },
    resize,
    destroy() {
      ro.disconnect();
      document.removeEventListener('mousedown', pressed, true);
      members?.charts.delete(self);
      if (members && !members.charts.size) GROUPS.delete(group);
      u.destroy();
    },
  };
  el.chart = handle; // for the browser console and the UI tests
  return handle;
}

const GROUPS = new Map(); // group -> {charts, range}: charts that zoom together and the range they share

function h(tag, attrs, text) {
  const e = document.createElement(tag);
  e.className = attrs.class;
  e.textContent = text;
  return e;
}

const pad2 = (n) => String(n).padStart(2, '0');

// A value as the server's hint says to print it: {kind: num | pace | clock | date, unit, digits, scale}. Without a
// hint, three significant figures (a date on a time axis). bare: leave the unit off (the low end of a range).
export function fmtValue(v, f, time = false, bare = false) {
  if (v == null || !Number.isFinite(v)) return '—';
  const kind = f?.kind || (time ? 'date' : 'num');
  const unit = !bare && f?.unit ? (f.unit === '%' ? ' %' : ` ${f.unit}`) : '';
  if (kind === 'date') {
    const d = new Date(v * 1000);
    return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
  }
  if (kind === 'pace') {
    const s = Math.round(v * 60);
    return `${Math.floor(s / 60)}:${pad2(s % 60)}${unit}`;
  }
  if (kind === 'clock') {
    const s = Math.round(Math.abs(v) * (f.scale || 1));
    const hms = s >= 3600 ? `${Math.floor(s / 3600)}:${pad2(Math.floor(s / 60) % 60)}:${pad2(s % 60)}` : `${Math.floor(s / 60)}:${pad2(s % 60)}`;
    return (v < 0 ? '−' : '') + hms + unit;
  }
  const digits = f ? f.digits : Math.max(0, 2 - Math.floor(Math.log10(Math.abs(v) || 1)));
  // grouped like the axis ticks (1,500)
  return v.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits }).replace('-', '−') + unit;
}

// Round ticks ({v, label}) covering [min, max] at a step of 1, 2 or 5 times a power of ten: the finest step that
// gives no more than `most` ticks, but never fewer than `least` unless no step does.
function roundTicks(min, max, least, most) {
  if (min == null || max == null || !Number.isFinite(min) || !Number.isFinite(max)) [min, max] = [0, 1];
  if (!(max > min)) {
    const pad = Math.abs(min) * 0.1 || 1;
    [min, max] = [min - pad, max + pad];
  }
  let prev = null;
  for (let e = Math.floor(Math.log10(max - min)) - 2; e < 30; e++) {
    for (const m of [1, 2, 5]) {
      const step = m * 10 ** e;
      const lo = Math.floor(min / step + 1e-9), hi = Math.ceil(max / step - 1e-9);
      const cur = { lo, n: hi - lo + 1, step, e };
      if (cur.n < least) return tickList(prev || cur);
      if (cur.n <= Math.max(least, most)) return tickList(cur);
      prev = cur;
    }
  }
  return tickList(prev);
}

function tickList({ lo, n, step, e }) {
  const digits = Math.max(0, -e);
  return Array.from({ length: n }, (_, k) => {
    const v = Number(((lo + k) * step).toFixed(digits));
    return { v, label: v.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits }).replace('-', '−') };
  });
}

function padRange(u, min, max) {
  const pad = max > min ? (max - min) * 0.04 : 1;
  return [min - pad, max + pad];
}

// Sunken 2 px bevel around the plot area, drawn in device pixels so the lines stay hard.
function drawBevel(u, k) {
  const { ctx, bbox: b } = u;
  const r = Math.max(1, Math.round(uPlot.pxRatio)) * k;
  const L = b.left, T = b.top, R = b.left + b.width, B = b.top + b.height;
  const edge = (c, x, y, w, hgt) => {
    ctx.fillStyle = c;
    ctx.fillRect(x, y, w, hgt);
  };
  edge(VGA.gray, L - 2 * r, T - 2 * r, b.width + 3 * r, r);
  edge(VGA.gray, L - 2 * r, T - 2 * r, r, b.height + 3 * r);
  edge('#0a0a0a', L - r, T - r, b.width + r, r);
  edge('#0a0a0a', L - r, T - r, r, b.height + r);
  edge('#ffffff', L - 2 * r, B + r, b.width + 4 * r, r);
  edge('#ffffff', R + r, T - 2 * r, r, b.height + 4 * r);
  edge('#dfdfdf', L - r, B, b.width + 2 * r, r);
  edge('#dfdfdf', R, T - r, r, b.height + 2 * r);
}

function drawSpans(u, spans, fillOf, k) {
  const { ctx, bbox: b } = u;
  const r = Math.max(1, Math.round(uPlot.pxRatio)) * k;
  ctx.save();
  ctx.beginPath();
  ctx.rect(b.left, b.top, b.width, b.height);
  ctx.clip();
  for (const [x0, x1, color = VGA.gray] of spans) {
    const a = Math.round(u.valToPos(x0, 'x', true)), z = Math.round(u.valToPos(x1, 'x', true));
    ctx.fillStyle = fillOf(color);
    ctx.fillRect(a, b.top, Math.max(r, z - a), b.height);
    ctx.fillStyle = color;
    ctx.fillRect(a, b.top, r, b.height);
    ctx.fillRect(z, b.top, r, b.height);
  }
  ctx.restore();
}

function drawRibbon(u, ribbon, k) {
  if (!ribbon.length) return;
  const { ctx, bbox: b } = u;
  const r = Math.max(1, Math.round(uPlot.pxRatio)) * k;
  ctx.save();
  ctx.beginPath();
  ctx.rect(b.left, b.top, b.width, b.height);
  ctx.clip();
  for (const [x0, x1, color, thin] of ribbon) {
    const a = Math.round(u.valToPos(x0, 'x', true)), z = Math.round(u.valToPos(x1, 'x', true));
    const hgt = (thin ? 2 : 4) * r;
    ctx.fillStyle = color;
    ctx.fillRect(a, b.top + b.height - hgt, Math.max(r, z - a), hgt);
  }
  ctx.restore();
}

function drawWhiskers(u, whiskers, colors, k) {
  if (!whiskers.length) return;
  const { ctx, bbox: b } = u;
  const r = Math.max(1, Math.round(uPlot.pxRatio)) * k;
  ctx.save();
  ctx.beginPath();
  ctx.rect(b.left, b.top, b.width, b.height);
  ctx.clip();
  for (const w of whiskers) {
    const xs = u.data[0], mid = u.data[w.mid], lo = u.data[w.lo], hi = u.data[w.hi];
    if (!xs || !mid) continue;
    ctx.fillStyle = w.color || colors[w.mid - 1];
    for (let i = 0; i < xs.length; i++) {
      if (mid[i] == null || xs[i] == null) continue;
      const px = Math.round(u.valToPos(xs[i], 'x', true));
      const pm = Math.round(u.valToPos(mid[i], 'y', true));
      if (lo?.[i] != null && hi?.[i] != null) {
        const pl = Math.round(u.valToPos(lo[i], 'y', true));
        const ph = Math.round(u.valToPos(hi[i], 'y', true));
        const top = Math.min(pl, ph), bot = Math.max(pl, ph);
        ctx.fillRect(px, top, r, bot - top + r);
        ctx.fillRect(px - 3 * r, top, 7 * r, r);
        ctx.fillRect(px - 3 * r, bot, 7 * r, r);
      }
      ctx.fillRect(px - 2 * r, pm - 2 * r, 5 * r, 5 * r);
    }
  }
  ctx.restore();
}
