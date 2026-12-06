"""Klondike rules (static/js/solitaire/rules.js) and its deal checker (solver.js), run in the browser."""

import pytest
from conftest import serve

# Each test's script runs with the modules as R and S, and state({...}) building a position from card names.
PRELUDE = """
const R = await import('/js/solitaire/rules.js');
const S = await import('/js/solitaire/solver.js');
const cards = (names) => names.map(R.card);
const names = (cs) => cs.map(R.cardName);
const state = ({ stock = [], waste = [], f = [], t = [], hidden = [], draw = 1 }) => ({
  seed: 0, draw, moves: 0, stock: cards(stock), waste: cards(waste),
  foundations: [0, 1, 2, 3].map((i) => cards(f[i] || [])),
  tableau: [0, 1, 2, 3, 4, 5, 6].map((i) => cards(t[i] || [])),
  hidden: [0, 1, 2, 3, 4, 5, 6].map((i) => hidden[i] || 0),
});
const suitTo = (s, n) => R.RANKS.slice(0, n).map((r) => r + s);
"""


@pytest.fixture(scope="module")
def js(browser, tmp_path_factory):
    server = serve(tmp_path_factory.mktemp("solitaire"))
    url = next(server)
    page = browser.new_page()
    page.goto(url + "/js/solitaire/rules.js")  # any page of the app's origin, to import from
    yield lambda body: page.evaluate(f"async () => {{ {PRELUDE}\n{body} }}")
    page.close()
    server.close()


def test_a_seeded_deal_is_a_full_deck_with_the_top_of_each_column_face_up(js):
    r = js("""
      const a = R.deal(42), b = R.deal(42), c = R.deal(43);
      const all = [...a.stock, ...a.waste, ...a.foundations.flat(), ...a.tableau.flat()];
      return {
        count: all.length, distinct: new Set(all).size, inRange: all.every((x) => Number.isInteger(x) && x >= 0 && x < 52),
        lengths: a.tableau.map((p) => p.length), hidden: a.hidden, stock: a.stock.length, waste: a.waste.length,
        foundations: a.foundations.map((p) => p.length), moves: a.moves,
        topsLift: R.TABLEAU.every((t, i) => R.canLift(a, t, i)),
        hiddenLift: R.TABLEAU.some((t, i) => i > 0 && R.canLift(a, t, i - 1)),
        same: JSON.stringify(a) === JSON.stringify(b), differs: JSON.stringify(a.tableau) !== JSON.stringify(c.tableau),
        drawThree: R.deal(42, 3).draw, sameCards: JSON.stringify(R.deal(42, 3).tableau) === JSON.stringify(a.tableau),
      };
    """)
    assert (r["count"], r["distinct"], r["inRange"]) == (52, 52, True)
    assert r["lengths"] == [1, 2, 3, 4, 5, 6, 7]
    assert r["hidden"] == [0, 1, 2, 3, 4, 5, 6]  # one face-up card on each column
    assert (r["stock"], r["waste"], r["foundations"], r["moves"]) == (24, 0, [0, 0, 0, 0], 0)
    assert r["topsLift"] and not r["hiddenLift"]
    assert r["same"] and r["differs"]
    assert r["drawThree"] == 3 and r["sameCards"]


def test_tableau_moves(js):
    r = js("""
      const s = state({
        t: [['KS'], ['9C', 'QH'], ['QS'], [], ['JS', '10D', '9S'], ['KH', '5C'], ['2D', 'JH']],
        hidden: [0, 1, 0, 0, 0, 0, 1],
      });
      const before = JSON.stringify(s);
      const a = R.move(s, 't1', 1, 't0'); // red queen on black king
      const b = a && R.move(a, 't4', 0, 't0'); // a run of three onto it
      return {
        redOnBlack: a && { t0: names(a.tableau[0]), t1: names(a.tableau[1]), hidden: a.hidden[1], moves: a.moves },
        run: b && { t0: names(b.tableau[0]), t4: b.tableau[4].length, moves: b.moves },
        jackOnQueen: R.canDrop(s, 't6', 1, 't2'),
        flipped: R.move(s, 't6', 1, 't2')?.hidden[6],
        sameColour: R.canDrop(s, 't2', 0, 't0'),
        notKingToEmpty: R.canDrop(s, 't2', 0, 't3'),
        kingToEmpty: R.canDrop(s, 't0', 0, 't3'),
        runToWrongRank: R.canDrop(s, 't4', 1, 't2'),
        brokenRun: R.canLift(s, 't5', 0), brokenRunTop: R.canLift(s, 't5', 1),
        faceDown: R.canLift(s, 't1', 0) || R.canDrop(s, 't6', 0, 't3'),
        ontoItself: R.canDrop(s, 't0', 0, 't0'),
        ontoWasteOrStock: R.canDrop(s, 't2', 0, 'waste') || R.canDrop(s, 't2', 0, 'stock'),
        badPlaces: R.canLift(s, 't0', 5) || R.canLift(s, 't7', 0) || R.canLift(s, 'stock', 0) || R.canDrop(s, 't1', 1, 't9'),
        illegalIsNull: R.move(s, 't2', 0, 't0') === null,
        unchanged: JSON.stringify(s) === before,
      };
    """)
    assert r["redOnBlack"] == {"t0": ["KS", "QH"], "t1": ["9C"], "hidden": 0, "moves": 1}  # 9C turned face up
    assert r["run"] == {"t0": ["KS", "QH", "JS", "10D", "9S"], "t4": 0, "moves": 2}
    assert r["jackOnQueen"] and r["flipped"] == 0
    assert r["kingToEmpty"]
    for illegal in (
        "sameColour",
        "notKingToEmpty",
        "runToWrongRank",
        "brokenRun",
        "faceDown",
        "ontoItself",
        "ontoWasteOrStock",
        "badPlaces",
    ):
        assert r[illegal] is False, illegal
    assert r["brokenRunTop"] and r["illegalIsNull"]
    assert r["unchanged"]  # moves return new states


def test_foundation_moves(js):
    r = js("""
      const s = state({ waste: ['AH'], t: [['2H'], ['3H'], ['2S'], ['2C', 'AD'], ['4S']] });
      const a = R.move(s, 'waste', 0, 'f0');
      const b = R.move(a, 't0', 0, 'f0');
      const c = R.move(b, 't1', 0, 'f0');
      const homes = state({ f: [['AS'], [], ['AH']], t: [['2H'], ['AD'], ['2S'], ['3C']] });
      return {
        aceToEmpty: !!a, twoOnAce: !!b, threeOnTwo: names(c.foundations[0]),
        skipsRank: R.canDrop(a, 't1', 0, 'f0'),
        wrongSuit: R.canDrop(a, 't2', 0, 'f0'),
        notAceToEmpty: R.canDrop(s, 't2', 0, 'f1'),
        runOfTwo: R.canDrop(s, 't3', 0, 'f1'),
        topOfRun: R.canDrop(s, 't3', 1, 'f1'),
        backToTableau: R.canDrop(c, 'f0', 2, 't4'),
        notTopOfFoundation: R.canDrop(c, 'f0', 1, 't4'),
        homeForTwo: R.homeMove(homes, 't0'), homeForAce: R.homeMove(homes, 't1'),
        homeForNone: R.homeMove(homes, 't3'), homeFromFoundation: R.homeMove(homes, 'f0'),
      };
    """)
    assert r["aceToEmpty"] and r["twoOnAce"] and r["threeOnTwo"] == ["AH", "2H", "3H"]
    for illegal in ("skipsRank", "wrongSuit", "notAceToEmpty", "runOfTwo", "notTopOfFoundation"):
        assert r[illegal] is False, illegal
    assert r["topOfRun"] and r["backToTableau"]
    assert r["homeForTwo"] == {"src": "t0", "start": 0, "dst": "f2"}  # its suit's pile, not the first
    assert r["homeForAce"] == {"src": "t1", "start": 0, "dst": "f1"}  # the first empty one
    assert r["homeForNone"] is None and r["homeFromFoundation"] is None


def test_draw_one_turns_a_card_and_the_waste_goes_back_in_order(js):
    r = js("""
      const s = state({ stock: ['5C', '6D', '7S'] });
      const seen = [];
      let t = s;
      for (let k = 0; k < 4; k++) {
        t = R.draw(t);
        seen.push({ stock: names(t.stock), waste: names(t.waste), moves: t.moves });
      }
      let again = t;
      for (let k = 0; k < 8; k++) again = R.draw(again); // two more passes
      const full = R.draw(R.draw(R.draw(s)));
      return { seen, again: names(again.stock), belowTop: R.canLift(full, 'waste', 1), top: R.canLift(full, 'waste', 2),
               empty: R.draw(state({})) };
    """)
    assert r["seen"] == [
        {"stock": ["5C", "6D"], "waste": ["7S"], "moves": 1},
        {"stock": ["5C"], "waste": ["7S", "6D"], "moves": 2},
        {"stock": [], "waste": ["7S", "6D", "5C"], "moves": 3},
        {"stock": ["5C", "6D", "7S"], "waste": [], "moves": 4},  # turned over: the stock as it was
    ]
    assert r["again"] == ["5C", "6D", "7S"]  # as many passes as wanted
    assert r["belowTop"] is False and r["top"] is True
    assert r["empty"] is None


def test_draw_three_turns_three_and_only_the_top_one_plays(js):
    r = js("""
      const s = state({ stock: ['5C', '6D', '7S', '8H', 'AS', '10D', '9C'], draw: 3 });
      const a = R.draw(s), b = R.draw(a), c = R.draw(b), d = R.draw(c), e = R.draw(d);
      const played = R.move(a, 'waste', 2, 'f0');
      return {
        a: [names(a.stock), names(a.waste)], b: [names(b.stock), names(b.waste)], c: [names(c.stock), names(c.waste)],
        recycled: names(d.stock), wasteAfterRecycle: d.waste.length, secondPass: names(e.waste),
        underTop: R.canLift(a, 'waste', 1), top: R.canLift(a, 'waste', 2),
        afterPlay: played && R.cardName(played.waste[played.waste.length - 1]),
      };
    """)
    assert r["a"] == [["5C", "6D", "7S", "8H"], ["9C", "10D", "AS"]]  # the third card turned lies on top
    assert r["b"] == [["5C"], ["9C", "10D", "AS", "8H", "7S", "6D"]]
    assert r["c"] == [[], ["9C", "10D", "AS", "8H", "7S", "6D", "5C"]]  # the last turn has only one card
    assert r["recycled"] == ["5C", "6D", "7S", "8H", "AS", "10D", "9C"] and r["wasteAfterRecycle"] == 0
    assert r["secondPass"] == ["9C", "10D", "AS"]
    assert r["underTop"] is False and r["top"] is True
    assert r["afterPlay"] == "10D"  # the next card of the three takes its place


def test_undo_restores_each_earlier_state_exactly(js):
    r = js("""
      const g = new R.Game(R.deal(7));
      const snaps = [JSON.stringify(g.state)];
      let flips = 0, recycles = 0, homes = 0;
      const legal = () => {
        const s = g.state;
        for (const src of ['waste', ...R.TABLEAU]) { const m = R.homeMove(s, src); if (m) return m; }
        for (const [i, p] of s.tableau.entries()) {
          for (const dst of R.TABLEAU) if (s.hidden[i] > 0 && R.canDrop(s, `t${i}`, s.hidden[i], dst)) return { src: `t${i}`, start: s.hidden[i], dst };
        }
        for (const dst of R.TABLEAU) if (s.waste.length && R.canDrop(s, 'waste', s.waste.length - 1, dst)) return { src: 'waste', start: s.waste.length - 1, dst };
        return { draw: true };
      };
      for (let k = 0; k < 80; k++) {
        const before = g.state, a = legal();
        if (!g.play(a)) break;
        flips += g.state.hidden.reduce((x, y) => x + y) < before.hidden.reduce((x, y) => x + y);
        recycles += a.draw === true && !before.stock.length;
        homes += !!a.dst && a.dst[0] === 'f';
        snaps.push(JSON.stringify(g.state));
      }
      const illegal = g.play({ src: 't0', start: 0, dst: 'waste' });
      const depth = g.history.length;
      const restored = [];
      while (g.undo()) restored.push(JSON.stringify(g.state));
      return {
        played: snaps.length - 1, depth, flips, recycles, homes, illegal,
        exact: restored.every((s, i) => s === snaps[snaps.length - 2 - i]) && restored.length === snaps.length - 1,
        atStart: JSON.stringify(g.state) === snaps[0], moreUndo: g.undo(),
      };
    """)
    assert r["played"] == 80 and r["depth"] == 80
    assert r["flips"] > 0 and r["recycles"] > 0 and r["homes"] > 0  # the sequence covers each kind of change
    assert r["illegal"] is False
    assert r["exact"] and r["atStart"] and r["moreUndo"] is False


def test_win_detection_and_the_automatic_finish(js):
    r = js("""
      const all = (n) => [suitTo('S', n), suitTo('H', n), suitTo('D', n), suitTo('C', n)];
      const won = state({ f: all(13) });
      const replay = (s, plan) => plan.reduce((t, a) => t && R.apply(t, a), s);
      // every card face up: plays out, turning the waste over when its top card cannot go
      const open = state({ f: [suitTo('S', 9), suitTo('H', 13), suitTo('D', 13), suitTo('C', 13)],
                           waste: ['10S', 'JS'], t: [['KS'], ['QS']] });
      const plan = R.finishPlan(open);
      // draw three can leave the waste stuck: the same three come round each time
      const stuck = state({ f: [suitTo('S', 9), suitTo('H', 13), suitTo('D', 13), suitTo('C', 13)],
                            waste: ['10S', 'QS', 'JS'], t: [['KS']], draw: 3 });
      const hidden = state({ f: [suitTo('S', 11), suitTo('H', 13), suitTo('D', 13), suitTo('C', 13)], t: [['KS', 'QS']], hidden: [1] });
      return {
        won: R.isWon(won), notWon: R.isWon(open), plan: plan && plan.length, draws: plan && plan.filter((a) => a.draw).length,
        planWins: plan && R.isWon(replay(open, plan)), wonPlan: R.finishPlan(won),
        stuck: R.finishPlan(stuck), drawOne: R.isWon(replay({ ...stuck, draw: 1 }, R.finishPlan({ ...stuck, draw: 1 }) || [])),
        hidden: R.finishPlan(hidden), stock: R.finishPlan({ ...open, stock: open.waste, waste: [] }),
      };
    """)
    assert r["won"] and not r["notWon"]
    assert r["planWins"] and r["draws"] >= 1 and r["plan"] == 4 + r["draws"]
    assert r["wonPlan"] is None
    assert r["stuck"] is None and r["drawOne"]
    assert r["hidden"] is None and r["stock"] is None  # not every card is face up


def test_solver_solutions_replay_to_a_win_and_a_lost_cause_finds_none(js):
    r = js("""
      const out = {};
      for (const draw of [1, 3]) {
        let solved = 0, valid = 0;
        for (let seed = 1; seed <= 10; seed++) {
          const s = R.deal(seed, draw), plan = S.solve(s);
          if (plan) { solved++; valid += S.wins(s, plan); }
        }
        out[draw] = { solved, valid };
      }
      // all 52 cards in the columns, with only black cards face up and no ace among them: nothing can move
      const tops = ['2S', '2C', '4S', '4C', '6S', '6C', '8S'];
      const rest = [...Array(52).keys()].map(R.cardName).filter((n) => !tops.includes(n));
      const t = tops.map((top, i) => [...rest.slice(i * 7, i === 6 ? 52 : i * 7 + 7), top]);
      out.lost = S.solve(state({ t, hidden: t.map((p) => p.length - 1) }));
      return out;
    """)
    for draw in ("1", "3"):
        assert r[draw]["valid"] == r[draw]["solved"] >= 5, r
    assert r["lost"] is None
