// Klondike solitaire in one of the app's windows: the table, dragging, tapping and double-clicking, the Game menu,
// the move count and clock, the automatic finish and the win. The rules are in rules.js. app.js loads this module
// only when the window is asked for.

import { h, dialog, menuBar, closeMenu, load, save } from '../ui.js';
import * as R from './rules.js';
import { solve, wins } from './solver.js';

const PILES = ['stock', 'waste', ...R.FOUNDATIONS, ...R.TABLEAU];

// suit symbols on a 100 x 100 grid
const SUIT_PATHS = {
  S: 'M50 4C62 24 94 40 94 62c0 14-11 22-22 22-9 0-15-4-19-10 1 10 5 18 13 24H34c8-6 12-14 13-24-4 6-10 10-19 10-11 0-22-8-22-22C6 40 38 24 50 4z',
  H: 'M50 94C38 80 6 60 6 32 6 16 18 6 30 6c10 0 17 6 20 14 3-8 10-14 20-14 12 0 24 10 24 26 0 28-32 48-44 62z',
  D: 'M50 4Q66 30 86 50Q66 70 50 96Q34 70 14 50Q34 30 50 4z',
  C: 'M31 25a19 19 0 1 0 38 0a19 19 0 1 0-38 0M9 58a19 19 0 1 0 38 0a19 19 0 1 0-38 0M53 58a19 19 0 1 0 38 0a19 19 0 1 0-38 0M40 38v24h20V38zM47 60c0 16-4 26-13 36h32c-9-10-13-20-13-36z',
};

let opening = null;

// Opens the window (or returns the one already open) on a new game; seed picks the deal. Resolves to the window.
export function open({ seed } = {}) {
  opening ||= show(seed).catch((e) => {
    opening = null;
    throw e;
  });
  return opening;
}

let styles = null;
function stylesheet() {
  styles ||= new Promise((resolve, reject) => {
    const href = new URL('../../css/solitaire.css', import.meta.url).href;
    document.head.append(h('link', { rel: 'stylesheet', href, onload: resolve, onerror: () => reject(new Error('solitaire.css did not load')) }));
  });
  return styles;
}

const motion = () => !matchMedia('(prefers-reduced-motion: reduce)').matches;
const randomSeed = () => 1 + Math.floor(Math.random() * 999999);

function clockText(seconds) {
  const s = Math.floor(seconds);
  const mm = Math.floor(s / 60);
  return mm >= 60
    ? `${Math.floor(mm / 60)}:${String(mm % 60).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
    : `${mm}:${String(s % 60).padStart(2, '0')}`;
}

function pip(suit, cls) {
  const el = h('span', { class: cls });
  el.innerHTML = `<svg viewBox="0 0 100 100" aria-hidden="true"><path d="${SUIT_PATHS[suit]}"/></svg>`;
  return el;
}

// A card's face: the rank and suit in two corners and a large suit in the middle, or for a court card its letter.
function cardEl(c) {
  const rank = R.RANKS[R.rank(c) - 1];
  const suit = R.SUITS[R.suit(c)];
  const corner = (cls) => h('span', { class: cls }, h('b', {}, rank), pip(suit, 'sol-small'));
  const middle = R.rank(c) > 10
    ? h('span', { class: 'sol-court' }, h('b', {}, rank), pip(suit, 'sol-small'))
    : pip(suit, R.rank(c) === 1 ? 'sol-big sol-ace' : 'sol-big');
  return h('div', { class: `sol-card ${R.red(c) ? 'red' : 'black'}`, 'data-card': R.cardName(c) },
    h('div', { class: 'sol-face' }, corner('sol-index'), middle, corner('sol-index sol-turned')));
}

async function show(seed) {
  await stylesheet();
  let drawCount = load('solitaire-draw', 1) === 3 ? 3 : 1;
  let winnable = load('solitaire-winnable', false) === true;
  let game = null;
  let checked = false; // the solver won this deal
  let dealing = 0; // bumped by each deal, so that a search for a winnable one gives way to a later deal
  let closed = false;
  let selected = null; // {src, start} picked by a tap or click, waiting for a second one on where it goes
  let press = null; // the pointer held down on the table, and the cards it drags
  let lastTap = null;
  let finishing = null;
  let won = false;
  let ringed = false; // the win's ring is laid out
  let winTimer = null;
  let clock = { start: null, stop: null };
  let geo = null;
  const spots = new Map(); // card -> its place on the table, {x, y}
  const bottoms = []; // lowest edge of each column

  const cards = [...Array(52).keys()].map(cardEl);
  const slots = Object.fromEntries(PILES.map((id) => [id, h('div', { class: `sol-slot sol-slot-${id[0]}`, 'data-pile': id, 'data-index': -1 })]));
  const winText = h('p', {});
  const winBox = h('div', { class: 'window sol-won', hidden: true },
    h('div', { class: 'title-bar' }, h('div', { class: 'title-bar-text' }, 'You won')),
    h('div', { class: 'window-body' }, winText, h('button', { type: 'button', onclick: () => newGame() }, 'New game')));
  const felt = h('div', { class: 'sol-felt' }, Object.values(slots), cards, winBox);
  const menu = h('nav', { class: 'menubar' });
  const undoBtn = h('button', { type: 'button', onclick: () => undo() }, 'Undo');
  const newBtn = h('button', { type: 'button', onclick: () => newGame() }, 'New game');
  const movesEl = h('p', { class: 'status-bar-field sol-moves' });
  const timeEl = h('p', { class: 'status-bar-field sol-time' });
  const gameEl = h('p', { class: 'status-bar-field sol-game' });

  const d = dialog({
    title: 'Klondike',
    body: [
      h('div', { class: 'sol-bar' }, menu, h('div', { class: 'sol-buttons' }, undoBtn, newBtn)),
      felt,
      h('div', { class: 'status-bar sol-status' }, movesEl, timeEl, gameEl),
    ],
    buttons: [],
  });
  d.win.classList.add('sol-window');
  d.win.style.width = '';

  menuBar(menu, [{
    label: 'Game',
    items: () => [
      { label: 'New game', onClick: () => newGame() },
      { label: 'Undo', disabled: !canUndo(), onClick: () => undo() },
      { separator: true },
      { label: 'Draw one', checked: drawCount === 1, onClick: () => setDraw(1) },
      { label: 'Draw three', checked: drawCount === 3, onClick: () => setDraw(3) },
      { label: 'Winnable deals only', checked: winnable, onClick: () => save('solitaire-winnable', (winnable = !winnable)) },
      { separator: true },
      { label: 'Close', onClick: () => d.close(null) },
    ],
  }]);

  // ---- game ----
  function start(state, solved = false) {
    dealing++;
    clearInterval(finishing);
    clearTimeout(winTimer);
    finishing = null;
    game = new R.Game(state);
    checked = solved;
    selected = press = lastTap = null;
    won = ringed = false;
    clock = { start: null, stop: null };
    winBox.hidden = true;
    render(false);
    check();
  }

  // The deal for seed s, or a random one; with winnable deals on, a random one the solver can win. A search that
  // finds none in 30 deals (rare: most deals are found winnable at once) deals one unchecked and says so.
  async function newGame(s) {
    const ticket = ++dealing;
    if (s != null || !winnable) return start(R.deal(s ?? randomSeed(), drawCount));
    gameEl.textContent = 'Dealing…';
    for (let tries = 0; tries < 30; tries++) {
      await new Promise((r) => setTimeout(r, 0)); // lets the page draw, and a later request take over
      if (ticket !== dealing || closed) return;
      const state = R.deal(randomSeed(), drawCount);
      const plan = solve(state);
      if (plan && wins(state, plan)) return start(state, true);
    }
    start(R.deal(randomSeed(), drawCount));
    gameEl.textContent += ' (no winnable deal found)';
  }

  // The draw is part of the deal, so a change deals a new game.
  function setDraw(n) {
    if (n === drawCount) return;
    drawCount = n;
    save('solitaire-draw', n);
    newGame();
  }

  const canUndo = () => !won && !finishing && game?.history.length > 0;

  function undo() {
    if (!canUndo()) return;
    game.undo();
    selected = null;
    render();
  }

  function act(action) {
    if (finishing || won || !game.play(action)) return false;
    selected = null;
    clock.start ??= Date.now();
    render();
    check();
    return true;
  }

  // Won, or every card face up: the rest is played out by itself.
  function check() {
    if (R.isWon(game.state)) return win();
    const plan = R.finishPlan(game.state);
    if (!plan) return;
    finishing = setInterval(() => {
      game.play(plan.shift());
      render();
      if (plan.length) return;
      clearInterval(finishing);
      finishing = null;
      win();
    }, 70);
  }

  function win() {
    won = true;
    clock.stop = Date.now();
    selected = null;
    tick();
    undoBtn.disabled = true;
    winText.textContent = `All 52 cards are home, in ${game.state.moves} moves and ${clockText(elapsed())}.`;
    const fly = motion();
    winTimer = setTimeout(() => {
      ring(fly);
      winTimer = setTimeout(() => (winBox.hidden = false), fly ? 1500 : 0);
    }, fly ? 250 : 0);
  }

  // The win's flourish: the deck, suit by suit, spreads into a ring around the middle of the table.
  function ring(animate) {
    const { W, H, w, ch } = geo;
    const r = Math.min(W, H) / 2 - ch * 0.6;
    ringed = true;
    for (const [c, el] of cards.entries()) {
      const delay = `${c * 15}ms`;
      el.classList.remove('down', 'selected');
      el.style.transition = animate ? ['left', 'top', 'transform'].map((p) => `${p} 600ms ease-out ${delay}`).join(', ') : '';
      el.style.left = `${(W - w) / 2}px`;
      el.style.top = `${(H - ch) / 2}px`;
      el.style.zIndex = c + 1;
      el.style.transform = `rotate(${(c * 360) / 52}deg) translateY(${-r}px)`;
    }
  }

  const elapsed = () => (clock.start == null ? 0 : ((clock.stop ?? Date.now()) - clock.start) / 1000);
  function tick() {
    timeEl.textContent = `Time ${clockText(elapsed())}`;
  }
  const ticker = setInterval(tick, 1000);

  // ---- drawing ----
  function measure() {
    const W = felt.clientWidth;
    const H = felt.clientHeight;
    const gap = Math.max(3, Math.round(W / 90));
    // seven columns across, and room below the top row for columns of a few cards
    const w = Math.max(16, Math.min(Math.floor((W - 8 * gap) / 7), Math.floor((H - 3 * gap) / 3.4 / 1.4)));
    const ch = Math.round(w * 1.4);
    const x0 = Math.round((W - 7 * w - 6 * gap) / 2);
    geo = { W, H, w, ch, gap, x: (i) => x0 + i * (w + gap), top: gap, tab: 2 * gap + ch };
    felt.style.setProperty('--cw', `${w}px`);
    felt.style.setProperty('--ch', `${ch}px`);
  }

  // Lays the cards out from the state; animate: cards that moved slide from where they were.
  function render(animate = true) {
    if (!game) return; // still dealing
    const s = game.state;
    const before = animate && motion() ? cards.map((el) => el.getBoundingClientRect()) : null;
    const { w, ch, gap, x, top, tab, H } = geo;
    const lifted = selected ? R.pile(s, selected.src).slice(selected.start) : [];
    const put = (c, id, k, left, y, up) => {
      const el = cards[c];
      el.dataset.pile = id;
      el.dataset.index = k;
      el.classList.toggle('down', !up);
      el.classList.toggle('selected', lifted.includes(c));
      Object.assign(el.style, { left: `${left}px`, top: `${y}px`, zIndex: k + 1, transform: '', transition: '' });
      spots.set(c, { x: left, y });
    };
    s.stock.forEach((c, k) => put(c, 'stock', k, x(0), top, false));
    // draw three fans out the top three of the waste
    const fan = s.draw === 3 ? Math.min(3, s.waste.length) : 1;
    s.waste.forEach((c, k) => put(c, 'waste', k, x(1) + Math.max(0, k - s.waste.length + fan) * Math.round(w * 0.22), top, true));
    s.foundations.forEach((p, i) => p.forEach((c, k) => put(c, `f${i}`, k, x(3 + i), top, true)));
    s.tableau.forEach((p, i) => {
      // squeeze a long column to fit the table
      const down = s.hidden[i];
      let dh = Math.max(2, Math.round(ch * 0.1));
      let du = Math.round(ch * 0.28);
      const need = down * dh + Math.max(0, p.length - down - 1) * du;
      const room = H - gap - tab - ch;
      if (need > room && room > 0) {
        dh *= room / need;
        du *= room / need;
      }
      let y = tab;
      p.forEach((c, k) => {
        put(c, `t${i}`, k, x(i), y, k >= down);
        if (k < p.length - 1) y += k < down ? dh : du;
      });
      bottoms[i] = y + ch;
    });
    for (const id of PILES) {
      const i = Number(id[1]);
      const [left, y] = id === 'stock' ? [x(0), top] : id === 'waste' ? [x(1), top] : id[0] === 'f' ? [x(3 + i), top] : [x(i), tab];
      Object.assign(slots[id].style, { left: `${left}px`, top: `${y}px` });
    }
    slots.stock.classList.toggle('recycle', !s.stock.length && s.waste.length > 0);
    if (before) {
      for (const [c, el] of cards.entries()) {
        const a = before[c];
        const b = el.getBoundingClientRect();
        const dx = a.left - b.left;
        const dy = a.top - b.top;
        if (Math.abs(dx) + Math.abs(dy) < 1) continue;
        const z = 500 + Number(el.style.zIndex); // above the cards it passes
        el.animate([{ transform: `translate(${dx}px, ${dy}px)`, zIndex: z }, { transform: 'none', zIndex: z }], { duration: 150, easing: 'ease-out' });
      }
    }
    movesEl.textContent = `Moves ${s.moves}`;
    gameEl.textContent = `Game ${s.seed}, draw ${s.draw === 3 ? 'three' : 'one'}${checked ? ', winnable' : ''}`;
    undoBtn.disabled = !canUndo();
    tick();
  }

  // ---- pointer: drag a card or run, or tap (click) to pick it up and tap where it goes ----
  felt.addEventListener('pointerdown', (ev) => {
    if (!game || press || finishing || won || ev.button !== 0) return;
    const el = ev.target.closest('[data-pile]');
    if (!el) {
      if (selected) {
        selected = null;
        render(false);
      }
      return;
    }
    ev.preventDefault();
    press = { src: el.dataset.pile, start: Number(el.dataset.index), id: ev.pointerId, x: ev.clientX, y: ev.clientY, drag: null };
    felt.setPointerCapture(ev.pointerId);
  });

  felt.addEventListener('pointermove', (ev) => {
    if (!press || ev.pointerId !== press.id) return;
    const dx = ev.clientX - press.x;
    const dy = ev.clientY - press.y;
    if (!press.drag) {
      if (Math.hypot(dx, dy) < 5 || !R.canLift(game.state, press.src, press.start)) return;
      if (selected) {
        selected = null;
        render(false);
      }
      press.drag = R.pile(game.state, press.src).slice(press.start);
      press.drag.forEach((c, k) => {
        const el = cards[c];
        el.getAnimations().forEach((a) => a.cancel());
        el.classList.add('dragging');
        el.style.zIndex = 800 + k;
      });
    }
    for (const c of press.drag) cards[c].style.transform = `translate(${dx}px, ${dy}px)`;
  });

  felt.addEventListener('pointerup', (ev) => {
    if (!press || ev.pointerId !== press.id) return;
    const p = press;
    press = null;
    if (!p.drag) return tap(p);
    for (const c of p.drag) cards[c].classList.remove('dragging');
    const dst = dropTarget(p, ev.clientX - p.x, ev.clientY - p.y);
    if (!dst || !act({ src: p.src, start: p.start, dst })) render(); // slides back
  });

  felt.addEventListener('pointercancel', (ev) => {
    if (!press || ev.pointerId !== press.id) return;
    const dragged = press.drag;
    press = null;
    if (dragged) {
      for (const c of dragged) cards[c].classList.remove('dragging');
      render();
    }
  });

  // The legal pile the dragged cards overlap most.
  function dropTarget(p, dx, dy) {
    const { w, ch, x, top, tab } = geo;
    const at = spots.get(R.pile(game.state, p.src)[p.start]);
    const a = { x: at.x + dx, y: at.y + dy };
    let best = null;
    let most = 0;
    for (const dst of [...R.FOUNDATIONS, ...R.TABLEAU]) {
      if (!R.canDrop(game.state, p.src, p.start, dst)) continue;
      const i = Number(dst[1]);
      const b = dst[0] === 'f' ? { x: x(3 + i), y: top, h: ch } : { x: x(i), y: tab, h: Math.max(ch, bottoms[i] - tab) };
      const area = Math.max(0, Math.min(a.x, b.x) + w - Math.max(a.x, b.x)) * Math.max(0, Math.min(a.y + ch, b.y + b.h) - Math.max(a.y, b.y));
      if (area > most) {
        most = area;
        best = dst;
      }
    }
    return best;
  }

  // A tap on the stock deals; on a card, picks it (and what lies on it) up, or puts down what was picked up. A
  // second quick tap on the same card sends it home to a foundation when it can go.
  function tap(p) {
    const s = game.state;
    if (p.src === 'stock') {
      selected = null;
      if (!act({ draw: true })) render(false);
      return;
    }
    const now = performance.now();
    const again = lastTap?.src === p.src && lastTap.start === p.start && now - lastTap.t < 450;
    lastTap = again ? null : { src: p.src, start: p.start, t: now };
    if (again) {
      const home = R.homeMove(s, p.src);
      if (home?.start === p.start && act(home)) return;
    }
    if (selected && selected.src !== p.src && act({ ...selected, dst: p.src })) return;
    const same = selected?.src === p.src && selected.start === p.start;
    selected = !again && !same && R.canLift(s, p.src, p.start) ? { src: p.src, start: p.start } : null;
    render(false);
  }

  const keys = (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'z') {
      ev.preventDefault();
      undo();
    }
  };
  document.addEventListener('keydown', keys);

  const resized = new ResizeObserver(() => {
    measure();
    render(false);
    if (ringed) ring(false);
  });

  d.result.then(() => {
    closed = true;
    clearInterval(ticker);
    clearInterval(finishing);
    clearTimeout(winTimer);
    resized.disconnect();
    document.removeEventListener('keydown', keys);
    closeMenu();
    opening = null;
  });

  // for tests and the browser console
  d.win.solitaire = { newGame, load: (state) => start(state), state: () => game?.state };

  measure();
  newGame(seed);
  resized.observe(felt);
  return d.win;
}
