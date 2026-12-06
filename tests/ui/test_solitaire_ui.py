"""The solitaire window: opened by five quick clicks on the title bar's icon, played with the mouse and by touch,
and closed again with the app as it was."""

import json
import re

from conftest import PNG, TILE_HOSTS
from playwright.sync_api import expect

# What the app shows outside the game, to compare before and after.
SHELL = """() => ({
  heading: document.getElementById('title').textContent,
  tab: document.querySelector('.top-tabs [role=tab][aria-selected=true]').textContent,
  status: document.getElementById('status-msg').textContent,
  layers: document.querySelectorAll('.modal-layer, .popup-menu').length,
  body: document.body.children.length,
  selection: getSelection().toString(),
  storage: Object.keys(localStorage).filter((k) => !k.includes('solitaire')).sort(),
})"""

LOADED = "() => performance.getEntriesByType('resource').some((e) => e.name.includes('solitaire'))"

# A deal where the top card of column src can go on column dst's but not on column bad's.
FIND_MOVE = """async () => {
  const R = await import('/js/solitaire/rules.js');
  for (let seed = 1; seed < 500; seed++) {
    const s = R.deal(seed);
    for (let i = 1; i < 7; i++) for (let j = 0; j < 7; j++) {
      if (!R.canDrop(s, `t${i}`, i, `t${j}`)) continue;
      const bad = [0, 1, 2, 3, 4, 5, 6].find((k) => k !== i && k !== j && !R.canDrop(s, `t${i}`, i, `t${k}`));
      return { seed, src: i, dst: j, bad, card: R.cardName(s.tableau[i][i]), onto: R.cardName(s.tableau[j][j]) };
    }
  }
}"""

# A deal with an ace on top of a column.
FIND_ACE = """async () => {
  const R = await import('/js/solitaire/rules.js');
  for (let seed = 1; seed < 500; seed++) {
    const s = R.deal(seed);
    const i = s.tableau.findIndex((p) => R.rank(p[p.length - 1]) === 1);
    if (i >= 0) return { seed, card: R.cardName(s.tableau[i][i]) };
  }
}"""

# Foundations up to the tens; the last hidden card, the jack of hearts, lies under the queen of spades, which can go
# on the king of hearts.
LAST_HIDDEN = """async (w) => {
  const R = await import('/js/solitaire/rules.js');
  const cards = (ns) => ns.map(R.card);
  const upTo10 = (s) => cards(R.RANKS.slice(0, 10).map((r) => r + s));
  const t = [['JH', 'QS'], ['KH'], ['KS', 'QD', 'JS'], ['KD', 'QC', 'JD'], ['KC', 'QH', 'JC'], [], []];
  w.solitaire.load({ seed: 1, draw: 1, moves: 0, stock: [], waste: [], foundations: ['S', 'H', 'D', 'C'].map(upTo10),
                     tableau: t.map(cards), hidden: [1, 0, 0, 0, 0, 0, 0] });
}"""


def open_game(page, tap=False):
    icon = page.locator(".title-bar .app-icon")
    for _ in range(5):
        icon.tap() if tap else icon.click()
    win = page.locator(".sol-window")
    expect(win).to_be_visible()
    return win


def centre(box, dy=None):
    return box["x"] + box["width"] / 2, box["y"] + (box["height"] / 2 if dy is None else dy)


def drag(page, card, onto):
    x0, y0 = centre(card.bounding_box(), 10)
    x1, y1 = centre(onto.bounding_box())
    page.mouse.move(x0, y0)
    page.mouse.down()
    page.mouse.move(x1, y1, steps=8)
    page.mouse.up()


def test_five_quick_clicks_open_the_game_and_closing_leaves_the_app_as_it_was(app):
    icon = app.locator(".title-bar .app-icon")
    game = app.locator(".sol-window")
    before = app.evaluate(SHELL)
    icon.click()
    app.wait_for_timeout(300)
    expect(game).to_have_count(0)
    icon.dblclick()
    app.wait_for_timeout(300)
    expect(game).to_have_count(0)
    app.wait_for_timeout(2000)  # those clicks are now too long ago to count
    for _ in range(4):
        icon.click()
    app.wait_for_timeout(300)
    expect(game).to_have_count(0)
    assert app.evaluate(SHELL) == before
    assert not app.evaluate(LOADED)  # nothing of the game is loaded until it is asked for

    icon.click()  # the fifth within two seconds
    expect(game).to_be_visible()
    expect(game.locator(":scope > .title-bar")).to_have_text("Klondike")
    expect(game.locator(".sol-card")).to_have_count(52)
    assert app.evaluate("getSelection().toString()") == ""

    # Escape closes the Game menu first, and only then the window
    game.get_by_role("button", name="Game", exact=True).click()
    expect(app.locator(".popup-menu")).to_have_count(1)
    app.keyboard.press("Escape")
    expect(app.locator(".popup-menu")).to_have_count(0)
    expect(game).to_be_visible()

    game.get_by_role("button", name="Close").click()
    expect(game).to_have_count(0)
    assert app.evaluate(SHELL) == before


def test_drag_click_and_double_click_moves_undo_and_the_draw_option(app):
    win = open_game(app)
    moves = win.locator(".sol-moves")
    undo = win.get_by_role("button", name="Undo")
    m = app.evaluate(FIND_MOVE)
    win.evaluate("(w, seed) => w.solitaire.newGame(seed)", m["seed"])
    card = win.locator(f"[data-card='{m['card']}']")
    onto = win.locator(f"[data-card='{m['onto']}']")
    bad = win.locator(f"[data-pile=t{m['bad']}][data-index='{m['bad']}']")
    expect(moves).to_have_text("Moves 0")
    expect(undo).to_be_disabled()

    # refused at an illegal column: it slides back
    was = card.bounding_box()
    drag(app, card, bad)
    expect(card).to_have_attribute("data-pile", f"t{m['src']}")
    app.wait_for_timeout(400)
    assert all(abs(card.bounding_box()[k] - was[k]) < 1 for k in ("x", "y"))
    expect(moves).to_have_text("Moves 0")

    # accepted at a legal one, and the card it uncovers turns face up
    drag(app, card, onto)
    expect(card).to_have_attribute("data-pile", f"t{m['dst']}")
    expect(card).to_have_attribute("data-index", str(m["dst"] + 1))
    expect(moves).to_have_text("Moves 1")
    under = win.locator(f"[data-pile=t{m['src']}][data-index='{m['src'] - 1}']")
    expect(under).not_to_have_class(re.compile(r"\bdown\b"))

    undo.click()
    expect(card).to_have_attribute("data-pile", f"t{m['src']}")
    expect(under).to_have_class(re.compile(r"\bdown\b"))
    expect(moves).to_have_text("Moves 0")
    expect(undo).to_be_disabled()

    # click to pick up, click where it goes
    card.click()
    expect(card).to_have_class(re.compile(r"\bselected\b"))
    onto.click()
    expect(card).to_have_attribute("data-pile", f"t{m['dst']}")
    expect(card).not_to_have_class(re.compile(r"\bselected\b"))

    # a click on the stock turns a card
    stock = win.locator(".sol-slot-s").bounding_box()
    app.mouse.click(*centre(stock))
    expect(win.locator(".sol-card[data-pile=waste]")).to_have_count(1)
    expect(moves).to_have_text("Moves 2")

    # a double-click sends an ace home
    ace = app.evaluate(FIND_ACE)
    win.evaluate("(w, seed) => w.solitaire.newGame(seed)", ace["seed"])
    win.locator(f"[data-card='{ace['card']}']").dblclick()
    expect(win.locator(f"[data-card='{ace['card']}']")).to_have_attribute("data-pile", "f0")

    # draw three, from the Game menu, deals a new game and is remembered
    win.get_by_role("button", name="Game", exact=True).click()
    app.locator(".popup-menu li", has_text="Draw three").click()
    expect(win.locator(".sol-game")).to_contain_text("draw three")
    expect(moves).to_have_text("Moves 0")
    app.mouse.click(*centre(stock))
    expect(win.locator(".sol-card[data-pile=waste]")).to_have_count(3)
    assert json.loads(app.evaluate("localStorage.getItem('mikes-app:solitaire-draw')")) == 3
    win.get_by_role("button", name="Close").click()
    win = open_game(app)
    expect(win.locator(".sol-game")).to_contain_text("draw three")


def test_winnable_deals_come_from_the_solver(app):
    win = open_game(app)
    win.get_by_role("button", name="Game", exact=True).click()
    app.locator(".popup-menu li", has_text="Winnable deals only").click()
    win.get_by_role("button", name="New game").click()
    expect(win.locator(".sol-game")).to_contain_text("winnable", timeout=10000)
    replay = """async (w) => {
      const R = await import('/js/solitaire/rules.js');
      const S = await import('/js/solitaire/solver.js');
      const s = w.solitaire.state();
      return S.wins(s, S.solve(s) || []);
    }"""
    assert win.evaluate(replay)


def test_touch_drag_on_a_phone_and_the_automatic_finish(browser, app_url):
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.route(TILE_HOSTS, lambda route: route.fulfill(status=200, content_type="image/png", body=PNG))
    page.goto(app_url)
    page.wait_for_selector("#route-list")
    win = open_game(page, tap=True)
    assert win.bounding_box()["width"] >= 389  # the whole screen
    right = win.locator(".sol-slot-t[data-pile=t6]").bounding_box()
    assert right["x"] + right["width"] <= 390

    win.evaluate(LAST_HIDDEN)
    queen = win.locator("[data-card=QS]")
    x0, y0 = centre(queen.bounding_box(), 8)
    x1, y1 = centre(win.locator("[data-card=KH]").bounding_box())
    cdp = ctx.new_cdp_session(page)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x0, "y": y0}]})
    for k in range(1, 9):
        point = {"x": x0 + (x1 - x0) * k / 8, "y": y0 + (y1 - y0) * k / 8}
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [point]})
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    # the jack of hearts turns up, every card is face up, and the rest plays itself out
    won = win.locator(".sol-won")
    expect(won).to_be_visible(timeout=10000)
    expect(won).to_contain_text("All 52 cards are home")
    expect(win.locator(".sol-card[data-pile^=f]")).to_have_count(52)
    expect(win.get_by_role("button", name="Undo")).to_be_disabled()
    ctx.close()
    assert not errors, errors
