// A run as an image to post: a window in the app's look with the run's numbers and its heart rate, elevation, and
// pace and GAP against distance. The plots are the app's own charts drawn three times over, off screen, then
// copied with the text onto one canvas and saved as a PNG. Every string and axis range comes from the server.

import { h, saveBlob } from './ui.js';
import { chart, VGA, FONT_FAMILY } from './chart.js';

// 1080 x 1350, a 4:5 portrait: the full width of a phone, and most of its height.
const W = 1080;
const H = 1350;
const K = 3; // the charts' scale: their 11 px text and 1 px lines become 33 px and 3 px
const PAD = 30; // inside the window's edge
const EDGE = 9; // the window's raised edge, three 3 px lines
const FACE = VGA.silver;

const font = (px, bold = false) => `${bold ? 'bold ' : ''}${px}px ${FONT_FAMILY}`;

// The text cut with an ellipsis to fit maxWidth at the context's font.
function fit(g, text, maxWidth) {
  if (g.measureText(text).width <= maxWidth) return text;
  let s = text;
  while (s.length && g.measureText(s + '…').width > maxWidth) s = s.slice(0, -1);
  return s + '…';
}

// A raised Windows 95 edge, as 98.css draws a window: light then white along the top and left, black then grey along
// the bottom and right.
function raised(g, x, y, w, hgt) {
  const r = K;
  const line = (c, x0, y0, w0, h0) => { g.fillStyle = c; g.fillRect(x0, y0, w0, h0); };
  line('#dfdfdf', x, y, w, r); line('#dfdfdf', x, y, r, hgt);
  line(VGA.black, x, y + hgt - r, w, r); line(VGA.black, x + w - r, y, r, hgt);
  line(VGA.white, x + r, y + r, w - 2 * r, r); line(VGA.white, x + r, y + r, r, hgt - 2 * r);
  line(VGA.gray, x + r, y + hgt - 2 * r, w - 2 * r, r); line(VGA.gray, x + w - 2 * r, y + r, r, hgt - 2 * r);
}

// Keys at the right end of a heading: [[label, colour, width], ...]; returns where they start.
function keys(g, items, right, mid) {
  g.font = font(33);
  g.textBaseline = 'middle';
  let x = right;
  for (const [label, color, width] of [...items].reverse()) {
    x -= g.measureText(label).width;
    g.fillStyle = VGA.black;
    g.fillText(label, x, mid);
    x -= 12 + 42;
    g.fillStyle = color;
    g.fillRect(x, Math.round(mid - (width * K) / 2), 42, width * K);
    x -= 30;
  }
  return x;
}

// One plot: its heading (title, keys) on the face, then the chart, drawn off screen and copied.
async function plot(g, host, top, height, p) {
  const head = 48;
  g.font = font(33);
  g.textBaseline = 'middle';
  g.fillStyle = VGA.black;
  const left = keys(g, p.keys, W - PAD, top + head / 2);
  g.font = font(33, true);
  g.fillStyle = VGA.black;
  g.fillText(fit(g, p.title, left - PAD - 12), PAD, top + head / 2);
  const el = h('div', { style: { width: `${W - 2 * PAD}px`, height: `${height - head}px` } });
  host.append(el);
  const c = chart(el, { scale: K, height: height - head, series: p.series, data: p.data, x: p.x, y: p.y });
  await new Promise((r) => setTimeout(r)); // uPlot draws in a microtask
  g.drawImage(c.u.ctx.canvas, PAD, top + head, W - 2 * PAD, height - head);
  c.destroy();
}

// The stats grid: the label above, the value below; values at one size, the largest every one fits at.
function stats(g, items, top, rowH, cols) {
  const cw = (W - 2 * PAD) / cols;
  const sizes = [55, 44, 33];
  const widest = (px) => Math.max(...items.map((s) => {
    g.font = font(px, true);
    const v = g.measureText(s.value).width;
    g.font = font(33);
    return v + (s.unit ? 9 + g.measureText(s.unit).width : 0);
  }));
  const vpx = sizes.find((px) => widest(px) <= cw - 18) ?? sizes[sizes.length - 1];
  g.textBaseline = 'alphabetic';
  items.forEach((s, i) => {
    const x = PAD + (i % cols) * cw;
    const y = top + Math.floor(i / cols) * rowH;
    g.fillStyle = VGA.black;
    g.font = font(33);
    g.fillText(fit(g, s.label, cw - 18), x, y + 33);
    g.font = font(vpx, true);
    g.fillText(s.value, x, y + 33 + 12 + vpx);
    if (s.unit) {
      const vw = g.measureText(s.value).width;
      g.font = font(33);
      g.fillText(s.unit, x + vw + 9, y + 33 + 12 + vpx);
    }
  });
}

// The session view's medal, three times over, its top left at (x, y): a ribbon over a gold disc.
function medal(g, x, y) {
  const p = (pts, c) => {
    g.beginPath();
    pts.forEach(([a, b], i) => (i ? g.lineTo : g.moveTo).call(g, x + a * K, y + b * K));
    g.closePath();
    g.fillStyle = c;
    g.fill();
  };
  p([[1, 0], [4, 0], [6.5, 5], [3.5, 5]], VGA.navy);
  p([[10, 0], [7, 0], [4.5, 5], [7.5, 5]], VGA.maroon);
  g.beginPath();
  g.arc(x + 5.5 * K, y + 9.5 * K, 4 * K, 0, 2 * Math.PI);
  g.fillStyle = '#ffd700';
  g.fill();
  g.lineWidth = K;
  g.strokeStyle = VGA.black;
  g.stroke();
}

function icon() {
  return new Promise((resolve) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);
    img.src = 'icon.png';
  });
}

// The image of share data ``d`` (GET .../sessions/{aid}/share) on a new canvas.
export async function render(d) {
  await Promise.all([document.fonts.load(font(33)), document.fonts.load(font(33, true))]);
  const cv = document.createElement('canvas');
  cv.width = W;
  cv.height = H;
  const g = cv.getContext('2d');
  let y = frame(g, H, d.title);
  stats(g, d.stats, y, 112, 3);
  y += 2 * 112 + 6;
  if (d.medals?.length) {
    y += 46;
    medal(g, PAD, y - 33);
    g.font = font(33, true);
    g.textBaseline = 'alphabetic';
    g.fillStyle = VGA.black;
    g.fillText(fit(g, `Records: ${d.medals.join(' · ')}`, W - 2 * PAD - 45), PAD + 45, y);
    y += 6;
  }
  g.font = font(33);
  g.textBaseline = 'alphabetic';
  g.fillStyle = VGA.black;
  for (const line of d.model_lines) {
    y += 40;
    g.fillText(fit(g, line, W - 2 * PAD), PAD, y);
  }
  y += 22;

  // the plots, sharing what is left
  const host = h('div', { style: { position: 'fixed', left: '-100000px', top: '0', width: `${W}px`, pointerEvents: 'none' } });
  document.body.append(host);
  try {
    const xr = { range: d.x.range };
    const panels = [];
    const hr = d.hr;
    const model = hr.held_out ? VGA.maroon : VGA.navy; // as the Sessions view draws them
    panels.push({
      weight: 1.0, title: hr.title,
      keys: [[hr.measured_label, VGA.gray, 1], [hr.model_label, model, 4 / 3]],
      series: [{ label: hr.measured_label, color: VGA.gray, width: 1 }, { label: hr.model_label, color: model, width: 4 / 3 }],
      data: [hr.x, hr.measured, hr.model], y: hr.axis,
    });
    if (d.elevation) {
      const e = d.elevation;
      panels.push({
        weight: 0.65, title: e.title, keys: [],
        series: [{ label: e.title, color: VGA.olive, width: 1, fill: 'rgba(128, 128, 0, 0.18)' }],
        data: [e.x, e.y], y: e.axis,
      });
    }
    const p = d.pace;
    panels.push({
      weight: 0.8, title: p.title,
      keys: [[p.pace_label, VGA.gray, 1], [p.gap_label, VGA.teal, 4 / 3]],
      series: [{ label: p.pace_label, color: VGA.gray, width: 1 }, { label: p.gap_label, color: VGA.teal, width: 4 / 3 }],
      data: [p.x, p.pace, p.gap], y: p.axis,
    });
    const axis = (28 + 14) * K; // the bottom chart's x tick labels and axis label
    const gap = 12;
    const room = H - EDGE - 6 - y - axis - gap * (panels.length - 1);
    const total = panels.reduce((a, q) => a + q.weight, 0);
    for (const [i, q] of panels.entries()) {
      const last = i === panels.length - 1;
      const hgt = Math.floor((room * q.weight) / total) + (last ? axis : 0);
      const x = last ? { ...xr, label: d.x.label } : { ...xr, bare: true };
      await plot(g, host, y, hgt, { ...q, x });
      y += hgt + (last ? 0 : gap);
    }
  } finally {
    host.remove();
  }

  // the credit, bottom right, level with the distance axis's label
  await credit(g, d.credit, y - (14 * K) / 2);
  return cv;
}

// The window, height hgt, with the title bar; returns where the content starts.
function frame(g, hgt, title) {
  g.fillStyle = FACE;
  g.fillRect(0, 0, W, hgt);
  raised(g, 0, 0, W, hgt);
  const tb = { x: EDGE, y: EDGE, w: W - 2 * EDGE, h: 66 };
  g.fillStyle = VGA.navy;
  g.fillRect(tb.x, tb.y, tb.w, tb.h);
  g.font = font(44, true);
  g.textBaseline = 'middle';
  g.fillStyle = VGA.white;
  g.fillText(fit(g, title, tb.w - 2 * 18), tb.x + 18, tb.y + tb.h / 2 + 2);
  return tb.y + tb.h + 18;
}

// The app's icon and name at the right edge, centred on y.
async function credit(g, text, y) {
  const img = await icon();
  g.font = font(33);
  g.textBaseline = 'middle';
  g.fillStyle = VGA.black;
  const tw = g.measureText(text).width;
  g.fillText(text, W - PAD - tw, y);
  if (img) g.drawImage(img, W - PAD - tw - 12 - 33, y - 33 / 2, 33, 33);
}

const LAP_ROW_H = 60; // a lap's row, shrunk (to no less than LAP_ROW_MIN) when the laps would not fit in H
const LAP_ROW_MIN = 30;

// The laps table of share data ``d`` on a new canvas as tall as its rows need: a heading of label and unit per
// column, then a row per lap on a white sunken panel, each column right-aligned, its text in the lap's colour.
export async function renderLaps(d) {
  await Promise.all([document.fonts.load(font(33)), document.fonts.load(font(33, true))]);
  const t = d.laps;
  const n = t.rows.length;
  const headH = 33 + 40 + 18;
  const foot = 18 + 40 + EDGE + 12;
  const top0 = EDGE + 66 + 18;
  const rowH = Math.max(LAP_ROW_MIN, Math.min(LAP_ROW_H, Math.floor((H - top0 - headH - foot) / n)));
  const px = Math.round(rowH * 0.6);
  const hgt = top0 + headH + n * rowH + foot;
  const cv = document.createElement('canvas');
  cv.width = W;
  cv.height = hgt;
  const g = cv.getContext('2d');
  const top = frame(g, hgt, `${d.title} · Laps`);

  // column widths: the widest of label, unit and cells; what is left spread evenly
  const width = (text, f) => { g.font = f; return g.measureText(text).width; };
  const widths = t.columns.map((c, j) => Math.max(width(c.label, font(33, true)), width(c.unit, font(33)),
    ...t.rows.map((r) => width(r.cells[j], font(px, j > 0)))));
  const spare = Math.max(0, (W - 2 * PAD - 2 * 12 - widths.reduce((a, b) => a + b, 0)) / t.columns.length);
  const rights = [];
  widths.reduce((x, w) => { rights.push(x + spare + w); return x + spare + w; }, PAD + 12);

  g.textBaseline = 'alphabetic';
  g.fillStyle = VGA.black;
  t.columns.forEach((c, j) => {
    g.font = font(33, true);
    g.fillText(c.label, rights[j] - g.measureText(c.label).width, top + 33);
    g.font = font(33);
    g.fillStyle = VGA.gray;
    g.fillText(c.unit, rights[j] - g.measureText(c.unit).width, top + 33 + 40);
    g.fillStyle = VGA.black;
  });
  const y0 = top + headH;
  g.fillStyle = VGA.white;
  g.fillRect(PAD, y0, W - 2 * PAD, n * rowH);
  t.rows.forEach((r, i) => {
    const y = y0 + i * rowH;
    if (i % 2) {
      g.fillStyle = '#e8e8e8';
      g.fillRect(PAD, y, W - 2 * PAD, rowH);
    }
    g.fillStyle = r.color || VGA.black; // the lap's GAP: slow dark blue to fast rose
    g.textBaseline = 'middle';
    r.cells.forEach((cell, j) => {
      g.font = font(px, j > 0);
      g.fillText(cell, rights[j] - g.measureText(cell).width, y + rowH / 2 + 2);
    });
  });
  // a sunken edge round the panel, as around the charts
  g.fillStyle = VGA.gray;
  g.fillRect(PAD - K, y0 - K, W - 2 * PAD + 2 * K, K);
  g.fillRect(PAD - K, y0 - K, K, n * rowH + 2 * K);
  g.fillStyle = VGA.white;
  g.fillRect(PAD - K, y0 + n * rowH, W - 2 * PAD + 2 * K, K);
  g.fillRect(W - PAD, y0 - K, K, n * rowH + 2 * K);

  await credit(g, d.credit, y0 + n * rowH + 18 + 20);
  return cv;
}

// Make the image of a run under a run fit (or, with ``laps``, of its laps table) and save it.
export async function shareImage(ctx, fid, aid, { laps = false } = {}) {
  const d = await ctx.api.get(ctx.p(`/fits/${fid}/sessions/${aid}/share`));
  if (laps && !d.laps) throw new Error('This run has fewer than two laps.');
  const cv = await (laps ? renderLaps(d) : render(d));
  const blob = await new Promise((resolve) => cv.toBlob(resolve, 'image/png'));
  saveBlob(blob, laps ? d.laps_filename : d.filename);
}
