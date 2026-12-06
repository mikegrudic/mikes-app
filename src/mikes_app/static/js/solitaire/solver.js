// Finds a way to win a deal, knowing where every card lies: used to deal only games that can be won, never as a
// hint. Depth-first over moves that make progress, skipping positions already seen; every step is a rules.js
// action, so a solution found is one the game itself accepts.

import * as R from './rules.js';

// The actions from state to a win, or null when none was found within maxNodes positions.
export function solve(state, { maxNodes = 20000 } = {}) {
  const seen = new Set();
  const path = [];
  let nodes = 0;
  const dfs = (s) => {
    if (R.isWon(s)) return true;
    if (++nodes > maxNodes) return false;
    const key = keyOf(s);
    if (seen.has(key)) return false;
    seen.add(key);
    for (const { actions, next } of options(s)) {
      path.push(...actions);
      if (dfs(next)) return true;
      path.length -= actions.length;
      if (nodes > maxNodes) return false;
    }
    return false;
  };
  return dfs(state) ? path : null;
}

// Whether actions, played from state, win it.
export function wins(state, actions) {
  let s = state;
  for (const a of actions) if (!(s = R.apply(s, a))) return false;
  return R.isWon(s);
}

// Positions that differ only in column order are alike; with draw one, so are those that differ only in how far
// through the stock the turning has gone, since any point of it can be reached by turning.
function keyOf(s) {
  const homes = [0, 0, 0, 0];
  for (const p of s.foundations) if (p.length) homes[R.suit(p[0])] = p.length;
  const cols = s.tableau.map((p, i) => `${s.hidden[i]}:${p.join(',')}`).sort().join('|');
  const cycle = s.waste.concat([...s.stock].reverse()).join(',');
  return `${homes}/${cols}/${cycle}/${s.draw === 1 ? '' : s.waste.length}`;
}

// A card is safe to send home when no card that could still need it as a base is left out of the foundations.
function safeHome(s, c) {
  if (R.rank(c) <= 2) return true;
  const homes = [0, 0, 0, 0];
  for (const p of s.foundations) if (p.length) homes[R.suit(p[0])] = p.length;
  return [0, 1, 2, 3].every((u) => (u === 1 || u === 2) === R.red(c) || homes[u] >= R.rank(c) - 1);
}

// The moves worth trying from s, most promising first, each as {actions, next}.
function options(s) {
  const out = [];
  const add = (actions, next) => next && out.push({ actions, next });

  // a safe move home is made without trying anything else
  for (const src of ['waste', ...R.TABLEAU]) {
    const m = R.homeMove(s, src);
    if (m && safeHome(s, R.pile(s, src)[m.start])) return [{ actions: [m], next: R.apply(s, m) }];
  }
  for (const src of R.TABLEAU) {
    const m = R.homeMove(s, src);
    if (m) add([m], R.apply(s, m));
  }
  // whole face-up runs that uncover a card or empty a column, those uncovering the most first
  const runs = R.TABLEAU.map((src, i) => ({ src, i })).filter(({ src, i }) => R.pile(s, src).length > s.hidden[i])
    .sort((a, b) => s.hidden[b.i] - s.hidden[a.i]);
  const later = [];
  for (const { src, i } of runs) {
    const start = s.hidden[i];
    for (const dst of R.TABLEAU) {
      if (!R.canDrop(s, src, start, dst)) continue;
      if (start === 0 && !R.pile(s, dst).length) continue; // a whole column to an empty one
      (start > 0 ? out : later).push({ actions: [{ src, start, dst }], next: R.apply(s, { src, start, dst }) });
    }
  }
  // the waste's cards, turning the stock as far as needed to reach each
  let t = s;
  const turns = [];
  const stocks = new Set(); // the stock's size says how far round it is
  while (t && !stocks.has(t.stock.length)) {
    stocks.add(t.stock.length);
    if (t.waste.length) {
      const start = t.waste.length - 1;
      for (const dst of [...R.FOUNDATIONS, ...R.TABLEAU]) {
        const m = { src: 'waste', start, dst };
        if (R.canDrop(t, 'waste', start, dst)) add([...turns, m], R.apply(t, m));
      }
    }
    turns.push({ draw: true });
    t = R.draw(t);
  }
  out.push(...later);
  // part of a run moved aside to free the card beneath for a foundation
  for (const [i, p] of s.tableau.entries()) {
    for (let start = s.hidden[i] + 1; start < p.length; start++) {
      const under = { ...s, tableau: s.tableau.map((q, j) => (j === i ? q.slice(0, start) : q)) };
      if (!R.homeMove(under, `t${i}`)) continue;
      for (const dst of R.TABLEAU) {
        const m = { src: `t${i}`, start, dst };
        if (R.canDrop(s, m.src, start, dst)) add([m], R.apply(s, m));
      }
    }
  }
  // back down from a foundation
  for (const src of R.FOUNDATIONS) {
    const p = R.pile(s, src);
    if (p.length < 2) continue;
    for (const dst of R.TABLEAU) {
      const m = { src, start: p.length - 1, dst };
      if (R.canDrop(s, src, m.start, dst)) add([m], R.apply(s, m));
    }
  }
  return out;
}
