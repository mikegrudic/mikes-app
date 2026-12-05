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

const FONT = '11px "Pixelated MS Sans Serif", Arial';

// Fill pattern for a confidence band: a 2x2 checker for 68 %, sparse dots for 95 %. Built in device pixels so
// each dot is one CSS pixel at any zoom. Bands nest cleanly because the 95 % dots sit on checker squares.
export function stipple(color, level = 68) {
  const r = Math.max(1, Math.round(uPlot.pxRatio));
  const n = level >= 90 ? 4 : 2;
  const c = document.createElement('canvas');
  c.width = c.height = n * r;
  const g = c.getContext('2d');
  g.fillStyle = color;
  g.fillRect(0, 0, r, r);
  g.fillRect((n / 2) * r, (n / 2) * r, r, r);
  return g.createPattern(c, 'repeat');
}

/*
 * chart(el, opts) draws into el and returns {u, setData, setCursor, clearSelect, resize, destroy}.
 *
 * opts.series:   [{label, color, width = 1, step: false | 'after' | 'before', dash, fill, line = true, spanGaps}]
 *                data[i + 1] belongs to series[i]; data[0] is x. line: false draws nothing (band edges,
 *                whisker ends).
 * opts.bands:    [{lower, upper, level: 68 | 95, color}]  data indices of the edges; filled with a stipple.
 * opts.whiskers: [{mid, lo, hi, color}]  data indices; an I-beam from lo to hi and a square at mid per x.
 * opts.x / y:    {label}; x.time for unix-second x values; y.log for a log axis; y.range [min, max];
 *                y.invert to put small values at the top; y.ticks [[value, label], ...] for fixed ticks.
 * opts.height:   px; omitted means fill el's height.
 * opts.group:    charts with the same group share a cursor and selection.
 * opts.legend:   show uPlot's legend under the plot.
 * opts.onCursor(x | null, idx | null)   user moved the cursor (not called for setCursor()).
 * opts.onSelect(x0, x1) | onSelect(null) user dragged a range on x, or cleared it with a click.
 */
export function chart(el, opts = {}) {
  const { series = [], bands = [], whiskers = [], x = {}, y = {}, group = null, legend = false, onCursor, onSelect } = opts;
  el.classList.add('chart');

  const colors = series.map((s, i) => s.color || PALETTE[i % PALETTE.length]);
  const uSeries = [{ label: x.label || 'x' }];
  series.forEach((s, i) => {
    const color = colors[i];
    uSeries.push({
      label: s.label || `series ${i + 1}`,
      stroke: color,
      width: s.line === false ? 0 : (s.width ?? 1),
      fill: s.fill,
      dash: s.dash,
      paths: s.step ? uPlot.paths.stepped({ align: s.step === 'before' ? -1 : 1 }) : undefined,
      spanGaps: !!s.spanGaps,
      points: { show: false },
      show: true,
    });
  });

  const axis = (label, side) => ({
    label, side, font: FONT, labelFont: FONT, stroke: '#000', gap: 4, labelGap: 2, labelSize: label ? 14 : 0,
    size: side === 3 ? 52 : x.time ? 40 : 28, // time ticks carry a second line (the year)
    grid: { stroke: VGA.gray, width: 1, dash: [1, 3] },
    ticks: { stroke: '#000', width: 1, size: 4 },
  });

  let quiet = false; // set while the cursor is moved from code, so onCursor only reports the user's moves
  let selected = false;

  const uOpts = {
    width: el.clientWidth || 300,
    height: opts.height || el.clientHeight || 150,
    pxAlign: 1,
    // series drawn without a line get no legend swatch; their values still show
    legend: { show: legend, markers: { stroke: (u, i) => (series[i - 1]?.line === false ? 'transparent' : colors[i - 1]) } },
    padding: [8, 10, 0, 0],
    scales: {
      // whisker charts plot discrete points, which need room at both ends
      x: { time: !!x.time, range: whiskers.length ? padRange : undefined },
      y: { distr: y.log ? 3 : 1, range: y.range },
    },
    axes: [axis(x.label, 2), axis(y.label, 3)],
    series: uSeries,
    bands: bands.map((b) => ({ series: [b.upper, b.lower], fill: stipple(b.color || VGA.navy, b.level) })),
    cursor: {
      y: false,
      points: { show: false },
      sync: group ? { key: group, setSeries: false } : undefined,
      drag: { x: !!onSelect, y: false, setScale: false },
    },
    select: { show: !!onSelect },
    hooks: {
      drawClear: [(u) => {
        const b = u.bbox;
        u.ctx.fillStyle = '#fff';
        u.ctx.fillRect(b.left, b.top, b.width, b.height);
      }],
      draw: [(u) => {
        drawWhiskers(u, whiskers, colors);
        drawBevel(u);
      }],
      setCursor: [(u) => {
        if (quiet || !onCursor) return;
        const i = u.cursor.idx;
        onCursor(i == null ? null : u.data[0][i], i ?? null);
      }],
      setSelect: [(u) => {
        if (!onSelect || u.select.width < 1) return;
        selected = true;
        const a = u.posToVal(u.select.left, 'x');
        const b = u.posToVal(u.select.left + u.select.width, 'x');
        onSelect(Math.min(a, b), Math.max(a, b));
      }],
    },
  };

  if (y.invert) uOpts.scales.y.dir = -1;
  if (y.ticks) {
    // fixed [[value, label], ...] ticks, e.g. paces labelled m:ss; on a short plot, ones that would collide are skipped
    uOpts.axes[1].splits = (u, i, min, max) => {
      const out = [];
      let last = null;
      for (const [v] of y.ticks) {
        if (v < min || v > max) continue;
        const pos = u.valToPos(v, 'y');
        if (last == null || Math.abs(pos - last) >= 13) out.push(v), (last = pos);
      }
      return out;
    };
    uOpts.axes[1].values = (u, splits) => splits.map((v) => y.ticks.find((t) => t[0] === v)?.[1] ?? '');
    uOpts.axes[1].filter = (u, splits) => splits; // a log axis would otherwise keep only its own round values
  }

  const u = new uPlot(uOpts, opts.data || [[], ...series.map(() => [])], el);

  // A click without a drag clears the selection. uPlot handles mouseup on the document, so check afterwards.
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

  // Touch scrubbing: a horizontal finger drag moves the cursor; vertical drags still scroll the page.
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
    const legendH = legend ? u.root.querySelector('.u-legend')?.offsetHeight || 0 : 0;
    const w = el.clientWidth;
    const hgt = opts.height || el.clientHeight - legendH;
    if (w > 0 && hgt > 0 && (w !== lastW || hgt !== lastH)) {
      lastW = w;
      lastH = hgt;
      u.setSize({ width: w, height: hgt });
    }
  };
  const ro = new ResizeObserver(() => requestAnimationFrame(resize));
  ro.observe(el);
  document.fonts?.ready.then(() => u.redraw(false, true)); // axis sizes depend on the web font's metrics

  return {
    u,
    setData(data, resetScales = true) {
      u.setData(data, resetScales);
    },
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
      u.destroy();
    },
  };
}

function padRange(u, min, max) {
  const pad = max > min ? (max - min) * 0.04 : 1;
  return [min - pad, max + pad];
}

// Sunken 2 px bevel around the plot area, drawn in device pixels so the lines stay hard.
function drawBevel(u) {
  const { ctx, bbox: b } = u;
  const r = Math.max(1, Math.round(uPlot.pxRatio));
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

function drawWhiskers(u, whiskers, colors) {
  if (!whiskers.length) return;
  const { ctx, bbox: b } = u;
  const r = Math.max(1, Math.round(uPlot.pxRatio));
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
