// Klondike rules, free of the DOM: the seeded deal, legal moves, the stock, undo and the automatic finish.
//
// A card is a number 0-51, suit * 13 + rank - 1, with suits in SUITS order. A state is plain data that is never
// changed in place; a move returns a new state, so undo simply keeps the earlier ones. Piles are named 'stock',
// 'waste', 'f0'-'f3' (foundations) and 't0'-'t6' (tableau columns); a column's first hidden[i] cards are face
// down. An action is {draw: true} or {src, start, dst}: the cards of pile src from index start onto pile dst.

export const SUITS = 'SHDC'; // spades, hearts, diamonds, clubs
export const RANKS = ['A', '2', '3', '4', '5', '6', '7', '8', '9', '10', 'J', 'Q', 'K'];
export const FOUNDATIONS = ['f0', 'f1', 'f2', 'f3'];
export const TABLEAU = ['t0', 't1', 't2', 't3', 't4', 't5', 't6'];

export const suit = (c) => Math.floor(c / 13);
export const rank = (c) => (c % 13) + 1;
export const red = (c) => suit(c) === 1 || suit(c) === 2;
export const cardName = (c) => RANKS[rank(c) - 1] + SUITS[suit(c)];

// 'QH' -> 37
export function card(name) {
  const s = SUITS.indexOf(name.slice(-1));
  const r = RANKS.indexOf(name.slice(0, -1)) + 1;
  if (s < 0 || r < 1) throw new Error(`not a card: ${name}`);
  return s * 13 + r - 1;
}

// mulberry32: a small seeded generator, so a game number always deals the same cards
function generator(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), a | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// Column i gets i + 1 cards, dealt across the columns a row at a time, its top card face up; the other 24 are the
// stock. draw: cards turned from the stock at a time (1 or 3).
export function deal(seed, draw = 1) {
  const next = generator(seed);
  const deck = [...Array(52).keys()];
  for (let i = 51; i > 0; i--) {
    const j = Math.floor(next() * (i + 1));
    [deck[i], deck[j]] = [deck[j], deck[i]];
  }
  const tableau = TABLEAU.map(() => []);
  for (let row = 0; row < 7; row++) for (let col = row; col < 7; col++) tableau[col].push(deck.pop());
  return { seed, draw, moves: 0, stock: deck, waste: [], foundations: [[], [], [], []], tableau, hidden: [0, 1, 2, 3, 4, 5, 6] };
}

export function pile(s, id) {
  if (id === 'stock' || id === 'waste') return s[id];
  const i = /^[ft][0-6]$/.test(id) ? Number(id[1]) : -1;
  return id[0] === 'f' ? s.foundations[i] : id[0] === 't' ? s.tableau[i] : undefined;
}

const top = (p) => p[p.length - 1];
const builds = (c, on) => rank(c) === rank(on) - 1 && red(c) !== red(on);

// Whether the cards of src from index start can be picked up: the top card of the waste or a foundation, or a
// face-up run of a column, each card one lower than the one beneath and of the other colour.
export function canLift(s, src, start) {
  const p = pile(s, src);
  if (!p || src === 'stock' || !(start >= 0 && start < p.length)) return false;
  if (src[0] !== 't') return start === p.length - 1;
  if (start < s.hidden[Number(src[1])]) return false;
  for (let k = start + 1; k < p.length; k++) if (!builds(p[k], p[k - 1])) return false;
  return true;
}

// Whether those cards can go on dst: a foundation takes one card, the ace on an empty one and then the same suit
// in order; a column takes the next lower rank of the other colour, and a king, with its run, when empty.
export function canDrop(s, src, start, dst) {
  const p = pile(s, dst);
  if (!p || src === dst || dst === 'stock' || dst === 'waste' || !canLift(s, src, start)) return false;
  const from = pile(s, src);
  const c = from[start];
  if (dst[0] === 'f') {
    if (start !== from.length - 1) return false;
    return p.length ? suit(c) === suit(top(p)) && rank(c) === rank(top(p)) + 1 : rank(c) === 1;
  }
  return p.length ? builds(c, top(p)) : rank(c) === 13;
}

function copy(s) {
  return {
    ...s,
    stock: [...s.stock],
    waste: [...s.waste],
    foundations: s.foundations.map((p) => [...p]),
    tableau: s.tableau.map((p) => [...p]),
    hidden: [...s.hidden],
  };
}

// The state after the move, or null when it is not allowed. A column's new top card turns face up.
export function move(s, src, start, dst) {
  if (!canDrop(s, src, start, dst)) return null;
  const next = copy(s);
  const from = pile(next, src);
  pile(next, dst).push(...from.splice(start));
  if (src[0] === 't') {
    const i = Number(src[1]);
    next.hidden[i] = Math.min(next.hidden[i], Math.max(0, from.length - 1));
  }
  next.moves++;
  return next;
}

// Turns s.draw cards (or what is left) from the stock onto the waste; with the stock empty, turns the waste over to
// be the stock again, as often as wanted. Null when both are empty.
export function draw(s) {
  if (!s.stock.length && !s.waste.length) return null;
  const next = copy(s);
  if (!next.stock.length) {
    next.stock = next.waste.reverse();
    next.waste = [];
  } else {
    for (let k = 0; k < s.draw && next.stock.length; k++) next.waste.push(next.stock.pop());
  }
  next.moves++;
  return next;
}

export function apply(s, a) {
  return a.draw ? draw(s) : move(s, a.src, a.start, a.dst);
}

// The move that sends the top card of src to a foundation, or null when there is none.
export function homeMove(s, src) {
  const p = pile(s, src);
  if (!p?.length || src[0] === 'f') return null;
  const dst = FOUNDATIONS.find((f) => canDrop(s, src, p.length - 1, f));
  return dst ? { src, start: p.length - 1, dst } : null;
}

export const isWon = (s) => s.foundations.every((p) => p.length === 13);

// Once every card is face up (the stock turned and no hidden card in the columns): the actions that finish the game
// by sending cards home, lowest first, turning the waste over as needed. Null when that cannot finish it, which
// draw three can do by leaving a card out of reach in the waste.
export function finishPlan(s) {
  if (s.stock.length || s.hidden.some(Boolean) || isWon(s)) return null;
  const plan = [];
  let idle = 0;
  while (!isWon(s)) {
    let a = null;
    for (const src of ['waste', ...TABLEAU]) {
      const m = homeMove(s, src);
      if (m && (!a || rank(top(pile(s, src))) < rank(top(pile(s, a.src))))) a = m;
    }
    if (a) idle = 0;
    else if (idle++ > 2 * (s.stock.length + s.waste.length) + 2) return null; // a full turn of the stock in vain
    else a = { draw: true };
    s = apply(s, a);
    if (!s) return null;
    plan.push(a);
  }
  return plan;
}

// A game and its undo history.
export class Game {
  constructor(state) {
    this.state = state;
    this.history = [];
  }

  play(action) {
    const next = apply(this.state, action);
    if (!next) return false;
    this.history.push(this.state);
    this.state = next;
    return true;
  }

  undo() {
    if (!this.history.length) return false;
    this.state = this.history.pop();
    return true;
  }
}
