import itertools
import random
import unittest

import minesweeper_bot as bot
import minesweeper_odds as odds


def brute_force(view, total):
    """Mine chance per hidden tile, by trying every layout."""
    hidden = sorted(bot._cells(view, "#"))
    rules = bot._constraints(view)
    layouts = [set(mines) for mines in itertools.combinations(hidden, total)
               if all(len(cells & set(mines)) == count for cells, count in rules.items())]
    return {cell: sum(cell in layout for layout in layouts) / len(layouts) for cell in hidden}


def random_view(rng, rows, cols, count, opened):
    cells = [(r, c) for r in range(rows) for c in range(cols)]
    mines = set(rng.sample(cells, count))
    view = [["#"] * cols for _ in range(rows)]
    for r, c in rng.sample([cell for cell in cells if cell not in mines], opened):
        n = len(bot.neighbours((r, c), rows, cols) & mines)
        view[r][c] = str(n) if n else "."
    return view


class MineChances(unittest.TestCase):
    def test_matches_brute_force_on_random_boards(self):
        rng = random.Random(3)
        for _ in range(60):
            view = random_view(rng, 4, 5, 5, 6)
            expected = brute_force(view, 5)
            actual = odds.mine_chances(bot._constraints(view), bot._cells(view, "#"), 5)
            self.assertEqual(actual.keys(), expected.keys())
            for cell, chance in expected.items():
                self.assertAlmostEqual(actual[cell], chance, places=9, msg=f"{cell} in {view}")

    def test_uses_the_mine_count_to_prove_tiles_safe(self):
        # Either one mine is shared by both numbers, or there are two. With one left, only sharing fits.
        view = [list("#1#1#")]
        rules = {frozenset({(0, 0), (0, 2)}): 1, frozenset({(0, 2), (0, 4)}): 1}
        self.assertEqual(odds.mine_chances(rules, bot._cells(view, "#"), 1), {(0, 0): 0, (0, 2): 1, (0, 4): 0})

    def test_reports_an_impossible_board(self):
        with self.assertRaises(ValueError):
            odds.mine_chances({frozenset({(0, 0)}): 1}, {(0, 0)}, 0)


def around(cell):
    return bot.neighbours(cell, 4, 5)


def exhaustive(layouts, opened, hidden):
    """Layouts won under perfect play, trying every tile with no shortcuts."""
    if len(layouts) == 1:
        return 1
    best = 0
    for cell in hidden - opened:
        parts = {}
        for layout in layouts:
            if cell not in layout:
                parts.setdefault(len(around(cell) & layout), []).append(layout)
        if parts and [len(part) for part in parts.values()] != [len(layouts)]:
            best = max(best, sum(exhaustive(part, opened | {cell}, hidden) for part in parts.values()))
    return best


class Endings(unittest.TestCase):
    def views(self):
        rng = random.Random(5)
        for _ in range(80):
            view = random_view(rng, 4, 5, 5, 9)
            hidden = bot._cells(view, "#")
            layouts = odds.mine_layouts(bot._constraints(view), hidden, 5, limit=12)
            if layouts and len(layouts) > 1:
                yield view, hidden, layouts

    def test_lists_every_layout(self):
        for view, hidden, layouts in self.views():
            rules = bot._constraints(view)
            expected = {frozenset(m) for m in itertools.combinations(sorted(hidden), 5)
                        if all(len(cells & set(m)) == n for cells, n in rules.items())}
            self.assertEqual(set(layouts), expected)

    def test_gives_up_past_the_limit(self):
        hidden = {(0, c) for c in range(5)}
        self.assertIsNone(odds.mine_layouts({}, hidden, 2, limit=9))
        self.assertEqual(len(odds.mine_layouts({}, hidden, 2, limit=10)), 10)

    def test_wins_as_often_as_exhaustive_search(self):
        checked = 0
        for _, hidden, layouts in self.views():
            cell, wins = odds.best_ending(layouts, hidden, around)
            self.assertEqual(wins, exhaustive(layouts, frozenset(), hidden))
            self.assertIn(cell, hidden)
            checked += 1
        self.assertGreater(checked, 20)


if __name__ == "__main__":
    unittest.main()
