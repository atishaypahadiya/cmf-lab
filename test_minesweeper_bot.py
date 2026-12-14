import io
import random
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

import minesweeper_bot as bot
import phone

OPENING = Image.open(Path(__file__).parent / "fixtures" / "opening.webp").convert("RGB")
FLAGGED = Image.open(Path(__file__).parent / "fixtures" / "flagged.webp").convert("RGB")
REVEALED = Image.open(Path(__file__).parent / "fixtures" / "mine.webp").convert("RGB")
EXPLODED = Image.open(Path(__file__).parent / "fixtures" / "exploded.webp").convert("RGB")
POPUP = Image.open(Path(__file__).parent / "fixtures" / "popup.webp").convert("RGB")
HIDDEN_ROW = "#" * 13
EXPECTED = [HIDDEN_ROW] * 10 + [
    "######212####",
    "####211.2####",
    "###31..13####",
    "1221...1#####",
    ".......112###",
    "...1221..1###",
    "...1##1..112#",
    ".112221....1#",
    ".2#2...12221#",
    ".2#2...1#####",
    ".1#21..1#####",
    ".1##1122#####",
    "12###########",
] + [HIDDEN_ROW] * 6


def painted(cell, draw):
    """The opening screenshot with one tile's interior repainted."""
    image = OPENING.copy()
    grid = bot.find_grid(OPENING)
    x, y = grid.center(cell)
    draw(ImageDraw.Draw(image), x, y)
    return bot.read_board(image, grid)[cell[0]][cell[1]]


class Vision(unittest.TestCase):
    def test_finds_grid(self):
        grid = bot.find_grid(OPENING)
        self.assertEqual((grid.rows, grid.cols), (29, 13))
        self.assertEqual((grid.xs[0], grid.ys[0], grid.xs[-1], grid.ys[-1]), (9, 232, 1071, 2391))

    def test_fills_boundaries_missing_from_an_opened_column(self):
        self.assertEqual(bot._fill_gaps([0, 80, 242, 323]), (0, 80, 161, 242, 323))

    def test_reads_boards_through_video_compression(self):
        for image, name in ((OPENING, "opening"), (FLAGGED, "flagged")):
            with self.subTest(name), io.BytesIO() as file:
                image.save(file, "JPEG", quality=90)
                lossy = Image.open(file).convert("RGB").point(bot.SNAP)
                grid = bot.find_grid(image)
                self.assertEqual(bot.read_board(lossy, grid), bot.read_board(image, grid))
                self.assertEqual(bot.read_counter(lossy), bot.read_counter(image))

    def test_rejects_screen_without_a_board(self):
        with self.assertRaises(phone.PhoneError):
            bot.find_grid(Image.new("RGB", (1080, 2400), "white"))

    def test_reads_real_board(self):
        board = bot.read_board(OPENING, bot.find_grid(OPENING))
        self.assertEqual(["".join(row) for row in board], EXPECTED)

    def test_reads_mine_counter(self):
        self.assertEqual(bot.read_counter(OPENING), 56)

    def test_reads_real_flag_and_counter(self):
        board = bot.read_board(FLAGGED, bot.find_grid(FLAGGED))
        self.assertEqual(bot._cells(board, "F"), {(10, 5)})
        self.assertEqual(bot.read_counter(FLAGGED), 55)

    def test_reads_every_digit_colour(self):
        for digit, colour in bot.DIGIT_COLOURS.items():
            with self.subTest(digit=digit):
                self.assertEqual(
                    painted((14, 0), lambda d, x, y: d.rectangle((x - 8, y - 15, x + 8, y + 15), fill=colour)), digit)

    def test_does_not_read_a_black_panel_as_seven(self):
        with self.assertRaises(bot.UnknownTile):
            painted((14, 0), lambda d, x, y: d.rectangle((x - 45, y - 40, x + 45, y + 40), fill="black"))

    def test_reads_mines_shown_after_a_loss(self):
        grid = bot.find_grid(OPENING)
        for tile in (REVEALED, EXPLODED):
            image = OPENING.copy()
            image.paste(tile, grid.box((0, 2))[:2])
            for view in (image, image.point(bot.SNAP)):
                self.assertEqual(bot._read_tile(view, grid, (0, 2)), bot.MINE)

    def test_a_dark_panel_edge_is_not_a_mine(self):
        grid = bot.find_grid(OPENING)
        cell = next(iter(bot._cells(bot.read_board(OPENING, grid), bot.BLANK)))
        left, top, right, bottom = grid.box(cell)
        for strip in ((left, top + 10, right, bottom), (left, top, right, bottom - 10)):
            image = OPENING.copy()
            image.paste((0, 0, 0), strip)
            with self.subTest(strip), self.assertRaises(bot.UnknownTile):
                bot._read_tile(image, grid, cell)

    def test_stops_on_an_unrecognised_tile(self):
        with self.assertRaisesRegex(bot.UnknownTile, "row 14, col 0") as caught:
            painted((14, 0), lambda d, x, y: d.rectangle((x - 15, y - 15, x + 15, y + 15), fill="magenta"))
        self.assertIn("(255, 0, 255)", str(caught.exception))
        self.assertIn("average RGB", str(caught.exception))
        self.assertEqual(caught.exception.crop.size, (81, 74))


def board(*rows):
    return [list(row) for row in rows]


class Solver(unittest.TestCase):
    def test_basic_rules(self):
        self.assertEqual(bot.solve(board("1#", "11")), (set(), {(0, 1)}))
        self.assertEqual(bot.solve(board("1F", "1#")), ({(1, 1)}, set()))

    def test_subset_deduction(self):
        safe, mines = bot.solve(board("####", "1211"))
        self.assertEqual(mines, {(0, 0), (0, 2)})
        self.assertEqual(safe, {(0, 1), (0, 3)})

    def test_no_mines_left_makes_everything_safe(self):
        self.assertEqual(bot.solve(board("F1#", "11#"), remaining=0)[0], {(0, 2), (1, 2)})

    def test_rejects_impossible_board(self):
        with self.assertRaisesRegex(phone.PhoneError, "inconsistent"):
            bot.solve(board("3#", ".."))

    def test_guess_prefers_lowest_risk(self):
        view = board("##1", "##1", "###", "###")
        for remaining in (2, None):
            chances = bot._chances(view, remaining)
            cell = bot.guess(view, chances, remaining, random.Random(0))
            self.assertLessEqual(chances[cell], min(chances.values()) + 0.02)

    def test_deductions_are_never_wrong_in_simulated_games(self):
        rng = random.Random(1)
        wins = 0
        for _ in range(60):
            rows, cols, count = 16, 13, 28
            cells = [(r, c) for r in range(rows) for c in range(cols)]
            start = (8, 6)
            opening = bot.neighbours(start, rows, cols) | {start}
            mines = set(rng.sample([c for c in cells if c not in opening], count))
            view = [["#"] * cols for _ in range(rows)]

            def reveal(cell):
                stack = [cell]
                while stack:
                    r, c = stack.pop()
                    if view[r][c] != "#":
                        continue
                    around = bot.neighbours((r, c), rows, cols)
                    n = len(around & mines)
                    view[r][c] = str(n) if n else "."
                    if not n:
                        stack.extend(around)

            reveal(start)
            while any("#" in row for row in view):
                left = count - sum(row.count("F") for row in view)
                safe, flags = bot.solve(view, left)
                self.assertFalse(safe & mines)
                self.assertLessEqual(flags, mines)
                for r, c in flags:
                    view[r][c] = "F"
                if not safe and not flags:
                    cell = bot.guess(view, bot._chances(view, left), left, rng)
                    if cell in mines:
                        break
                    safe = {cell}
                for cell in safe:
                    reveal(cell)
            else:
                wins += 1
        self.assertGreater(wins, 20)


def touch_windows(*windows):
    return "".join(f"  0: name=a1 {name}, id=1, inputConfig=0x0, touchableRegion={region}, ownerPid=1\n"
                   for name, region in windows)


class FakeGame:
    """Answers screenshots from a list and records the moves made."""

    instant = True

    def __init__(self, *images):
        self.images = list(images)
        self.has_won = False
        self.moves = []

    def won(self):
        return self.has_won

    def image(self):
        self.moves.append("image")
        return self.images.pop(0) if len(self.images) > 1 else self.images[0]

    def reveal(self, boxes):
        self.moves.append(("reveal", len(boxes)))

    def flag(self, boxes):
        self.moves.append(("flag", len(boxes)))


def play(game, **options):
    return bot.play(game, bot.find_grid(OPENING), timeout=0, log=lambda *_: None, **options)


class Play(unittest.TestCase):
    def test_retries_once_then_stops_when_nothing_registers(self):
        game = FakeGame(OPENING)
        with self.assertRaisesRegex(phone.PhoneError, "did not register"):
            play(game)
        self.assertEqual(game.moves, ["image", ("reveal", 20), "image", ("reveal", 20), "image"])

    def test_flags_only_when_asked(self):
        game = FakeGame(OPENING)
        with self.assertRaises(phone.PhoneError):
            play(game, flags=True)
        self.assertEqual(game.moves[:3], ["image", ("flag", 18), ("reveal", 20)])

    def test_reports_a_popup_over_the_board_with_the_last_move(self):
        result = play(FakeGame(OPENING, POPUP), limit=5)
        self.assertIn("pop-up", result)
        self.assertIn("(certain)", result)

    def test_reports_a_win(self):
        game = FakeGame(OPENING, POPUP)
        game.has_won = True
        self.assertEqual(play(game), "Won in 20 moves.")


class Plan(unittest.TestCase):
    def test_uses_the_whole_board_to_prove_a_tile_safe(self):
        # No single number settles this. Only the mine count does: with one mine left, both 1s must share it.
        view = board("#1#1#", "11.11")
        view[1] = list(".....")
        with mock.patch.object(bot, "_constraints", lambda v: {
                frozenset({(0, 0), (0, 2)}) & frozenset(bot._cells(v, "#")): 1 - (v[0][2] == "F"),
                frozenset({(0, 2), (0, 4)}) & frozenset(bot._cells(v, "#")): 1 - (v[0][2] == "F")}), \
                mock.patch.object(bot, "deduce", lambda v, left: (set(), set())):
            moves, note = bot._plan(view, 1, set(), random)
        self.assertEqual((sorted(cell for cell, _ in moves), note), ([(0, 0), (0, 4)], "certain"))

    def test_remembers_mines_without_flagging_them(self):
        known = set()
        view = bot.read_board(OPENING, bot.find_grid(OPENING))
        moves, note = bot._plan(view, 56, known, random)
        self.assertEqual((len(moves), {action for _, action in moves}, note), (20, {"reveal"}, "certain"))
        self.assertEqual(len(known), 18)

    def test_plays_bottom_rows_first(self):
        view = bot.read_board(OPENING, bot.find_grid(OPENING))
        rows = [row for (row, _), _ in bot._plan(view, 56, set(), random)[0]]
        self.assertEqual(rows, sorted(rows, reverse=True))

    def test_slow_input_takes_the_last_tiles_one_at_a_time(self):
        view = board("F1#", "11#")
        self.assertEqual(len(bot._plan(view, 0, set(), random, instant=False)[0]), 1)
        self.assertEqual(len(bot._plan(view, 0, set(), random, instant=True)[0]), 2)

    def test_has_nothing_to_do_when_only_mines_are_left(self):
        self.assertEqual(bot._plan(board("1#", "11"), None, set(), random)[0], [])

    def test_opens_a_fresh_board_in_a_corner(self):
        [((row, col), action)], _ = bot._plan(board(*["#####"] * 5), 5, set(), random)
        self.assertIn((row, col), {(0, 0), (0, 4), (4, 0), (4, 4)})

    def test_waits_while_tiles_are_still_opening(self):
        self.assertFalse(bot._settled(board("..#", "...")))
        self.assertTrue(bot._settled(board("..1#", "..1#")))


class SimulatedGame:
    """A real game whose taps sometimes get lost and take a few frames to show."""

    instant = True

    def __init__(self, seed, lost=0.3, delay=3):
        self.rng = random.Random(seed)
        self.rows, self.cols, self.count = 16, 13, 28
        self.lost, self.delay = lost, delay
        cells = [(r, c) for r in range(self.rows) for c in range(self.cols)]
        start = (self.rows // 2, self.cols // 2)
        clear = bot.neighbours(start, self.rows, self.cols) | {start}
        self.mines = set(self.rng.sample([c for c in cells if c not in clear], self.count))
        self.view = [["#"] * self.cols for _ in range(self.rows)]
        self.queue, self.frame, self.exploded, self.taps = [], 0, False, 0

    def image(self, wait=True):
        self.frame += 1
        for due, cell in [item for item in self.queue if item[0] <= self.frame]:
            self._open(cell)
        self.queue = [item for item in self.queue if item[0] > self.frame]
        return [row[:] for row in self.view]

    def _open(self, cell):
        if cell in self.mines:
            self.exploded = True
            self.view[cell[0]][cell[1]] = "*"
            return
        stack = [cell]
        while stack:
            r, c = stack.pop()
            if self.view[r][c] != "#":
                continue
            around = bot.neighbours((r, c), self.rows, self.cols)
            n = len(around & self.mines)
            self.view[r][c] = str(n) if n else "."
            if not n:
                stack.extend(around)

    def reveal(self, boxes):
        for cell in boxes:
            self.taps += 1
            if self.rng.random() > self.lost:
                self.queue.append((self.frame + self.delay, cell))

    def won(self):
        return False


class CellGrid:
    def box(self, cell):
        return cell


class Race(unittest.TestCase):
    def race(self, game, **options):
        notes = []
        with mock.patch.object(bot, "read_board", lambda view, grid: view), \
                mock.patch.object(bot, "read_counter", lambda view: game.count), \
                mock.patch.object(bot, "RETAP_AFTER", 0.002):
            result = bot.race(game, CellGrid(), rng=game.rng, log=notes.append, **options)
        return result, "".join(notes)

    def test_wins_despite_lost_and_late_taps(self):
        results = []
        for seed in range(25):
            game = SimulatedGame(seed)
            result, notes = self.race(game)
            results.append(result.startswith("Won"))
            if game.exploded:
                self.assertIn("guess", notes, "a tile called safe was a mine")
        self.assertGreater(sum(results), 8)

    def test_a_refused_tap_while_the_win_screen_opens_is_a_win(self):
        game = SimulatedGame(0, lost=0)
        game.reveal = mock.Mock(side_effect=bot.TileCovered("Stopped: None covers the tile"))
        game.won = mock.Mock(side_effect=[False, True])
        self.assertRegex(self.race(game)[0], "^Won")

    def test_stops_if_something_keeps_covering_the_board(self):
        game = SimulatedGame(0, lost=0)
        game.reveal = mock.Mock(side_effect=bot.TileCovered("Stopped: GAME_PANEL covers the tile"))
        with self.assertRaisesRegex(phone.PhoneError, "GAME_PANEL"):
            self.race(game, timeout=0.05)

    def test_gives_up_when_nothing_ever_registers(self):
        with self.assertRaisesRegex(phone.PhoneError, "did not register"):
            self.race(SimulatedGame(0, lost=1), timeout=0.05)


class WindowedGame(bot.GamePhone):
    def __init__(self, *windows):
        super().__init__(serial="fake")
        self.windows = touch_windows(*windows)

    def shell(self, command):
        if command != "dumpsys input":
            raise AssertionError(f"must not send {command}")
        return self.windows


FULL = "[0,0][1080,2400]"


class GamePhone(unittest.TestCase):
    def test_refuses_input_outside_the_game_board(self):
        game = WindowedGame((f"{bot.PACKAGE}/ads.AdActivity", FULL))
        for action in (game.reveal, game.flag):
            with self.assertRaisesRegex(phone.PhoneError, "AdActivity"):
                action([(90, 380, 171, 454)])

    def test_picks_spots_the_game_mode_handle_does_not_cover(self):
        game = WindowedGame(("GAME_ENTRY", "[0,300][67,548]"), (bot.BOARD_ACTIVITY, FULL))
        self.assertEqual(game._clear_points([(9, 380, 90, 454), (90, 380, 171, 454)]), [(78, 417), (130, 417)])

    def test_sends_nothing_if_any_tile_in_the_batch_is_covered(self):
        game = WindowedGame(("GAME_PANEL", "[0,300][1080,1148]"), (bot.BOARD_ACTIVITY, FULL))
        with self.assertRaisesRegex(phone.PhoneError, "GAME_PANEL"):
            game.reveal([(90, 2000, 171, 2074), (90, 380, 171, 454)])


if __name__ == "__main__":
    unittest.main()
