#!/usr/bin/env python3
"""Play the Minesweeper app (Draziw.Button.Mines) from screenshots."""

import argparse
import io
import math
import random
import sys
import time
from collections import Counter
from dataclasses import dataclass

from PIL import Image

import minesweeper_odds as odds
from live import LiveLink
from phone import Phone, PhoneError, touch_target

PACKAGE = "Draziw.Button.Mines"
WIN_ACTIVITY = f"{PACKAGE}/minesweeper.Button.Mines.gles.WinActivity"
BOARD_ACTIVITY = f"{PACKAGE}/minesweeper.Button.Mines.structure.PlayActivity"

HIDDEN, FLAG, BLANK, MINE = "#", "F", ".", "*"
WHITE, RED, BLACK = (255, 255, 255), (255, 0, 0), (0, 0, 0)
FACE, BORDER = (192, 192, 192), (128, 128, 128)
DIGIT_COLOURS = {
    "1": (0, 0, 255), "2": (0, 128, 0), "3": RED, "4": (0, 0, 128),
    "5": (128, 0, 0), "6": (0, 128, 128), "7": BLACK, "8": BORDER,
}

# The mine counter's three seven-segment digits on a 1080x2400 screen.
COUNTER_LEFT, COUNTER_PITCH = 22, 47
SEGMENTS = {"a": (21, 132), "b": (37, 147), "c": (37, 182), "d": (21, 196),
            "e": (4, 182), "f": (4, 147), "g": (21, 164)}
SEGMENT_DIGITS = {"abcdef": 0, "bc": 1, "abdeg": 2, "abcdg": 3, "bcfg": 4, "acdfg": 5,
                  "acdefg": 6, "abc": 7, "abcdefg": 8, "abcdfg": 9}

UNKNOWN_DENSITY = 0.2
# Deriving more than this costs up to 0.4 s a frame and finds nothing the exact odds miss.
MAX_CONSTRAINTS = 300
MAX_LAYOUTS = 60

FLAG_HOLD = 0.45
SETTLE_TIMEOUT = 1.5
QUIET = 0.25

# How long a tapped tile may stay closed before it is tapped again, how many taps
# go out between looks, and how old the overlay check before them may be.
RETAP_AFTER = 0.25
BURST = 4
MAX_CHECK_AGE = 0.15

# Video compression shifts colours slightly. Every colour the app draws uses only
# these four levels, so nudging near misses back keeps the exact matching below,
# while anything further off still counts as unrecognised.
LEVELS = (0, 128, 192, 255)
SNAP = [next((level for level in LEVELS if abs(value - level) <= 24), value) for value in range(256)] * 3


class ReadError(PhoneError):
    """The screen does not look like a readable board."""


class BoardCovered(ReadError):
    """A pop-up is dimming the board, as the app does when a game ends."""


class UnknownTile(ReadError):
    """A tile that matches no known appearance, with what is needed to add it."""

    def __init__(self, cell, crop, interior):
        self.cell, self.crop = cell, crop
        total = interior.width * interior.height
        colours = sorted(interior.getcolors(total), reverse=True)
        average = tuple(round(sum(n * colour[i] for n, colour in colours) / total) for i in range(3))
        main = ", ".join(f"{colour} {n / total:.0%}" for n, colour in colours[:5])
        super().__init__(f"Unrecognised tile at row {cell[0]}, col {cell[1]}: average RGB {average}; main colours {main}.")


@dataclass(frozen=True)
class Grid:
    """Tile boundaries. Kept as measured, because the app's tiles differ in size by a pixel."""
    xs: tuple
    ys: tuple

    @property
    def rows(self):
        return len(self.ys) - 1

    @property
    def cols(self):
        return len(self.xs) - 1

    def box(self, cell, inset=0.0):
        row, col = cell
        left, right, top, bottom = self.xs[col], self.xs[col + 1], self.ys[row], self.ys[row + 1]
        dx, dy = round((right - left) * inset), round((bottom - top) * inset)
        return left + dx, top + dy, right - dx, bottom - dy

    def center(self, cell):
        left, top, right, bottom = self.box(cell)
        return (left + right) // 2, (top + bottom) // 2


def _edges(length, samples, pixel):
    """Positions where a dark border meets a white bevel, which is where tiles start."""
    hits = Counter()
    for sample in samples:
        previous = None
        for position in range(length):
            colour = pixel(position, sample)
            if colour == WHITE and previous == BORDER:
                hits[position] += 1
            previous = colour
    return sorted(position for position, count in hits.items() if count >= 10)


def _fill_gaps(edges):
    """Add the boundaries hidden inside fully opened rows or columns."""
    gaps = [b - a for a, b in zip(edges, edges[1:])]
    if not gaps or min(gaps) < 20:
        raise ReadError("No Minesweeper board found on screen.")
    filled = [edges[0]]
    for start, gap in zip(edges, gaps):
        tiles = round(gap / min(gaps))
        filled += [start + round(gap * i / tiles) for i in range(1, tiles + 1)]
    return tuple(filled)


def find_grid(image):
    pixels = image.load()
    xs = _edges(image.width, range(0, image.height, 4), lambda x, y: pixels[x, y])
    ys = _edges(image.height, range(0, image.width, 4), lambda y, x: pixels[x, y])
    return Grid(_fill_gaps(xs), _fill_gaps(ys))


def _read_tile(image, grid, cell):
    left, top, right, bottom = grid.box(cell)
    middle = (left + right) // 2

    def strip(y):
        edge = image.crop((middle - 15, y, middle + 15, y + 4))
        return dict((colour, count / 120) for count, colour in edge.getcolors(120))

    upper, lower = strip(top + 3), strip(bottom - 8)
    white = upper.get(WHITE, 0)
    raised = white > 0.5
    interior = image.crop(grid.box(cell, inset=0.22))
    total = interior.width * interior.height
    share = {colour: count / total for count, colour in interior.getcolors(total)}.get

    # A half-drawn edge could pass a hidden tile off as an open one.
    if 0.1 < white < 0.9:
        raise UnknownTile(cell, image.crop(grid.box(cell)), interior)
    # A dark panel lying over the tile would hide at least one of the two edges.
    if share(BLACK, 0) > 0.4 and any(min(upper.get(face, 0), lower.get(face, 0)) > 0.5 for face in (FACE, RED)):
        return MINE
    if share(FACE, 0) > 0.95:
        return HIDDEN if raised else BLANK
    if raised:
        if share(RED, 0) > 0.03:
            return FLAG
    elif share(FACE, 0) < 0.2 and share(RED, 0) < 0.2:
        pass  # Too little tile showing: something is drawn over the board.
    else:
        digit, colour = max(DIGIT_COLOURS.items(), key=lambda item: share(item[1], 0))
        if share(colour, 0) > 0.05:
            return digit
    raise UnknownTile(cell, image.crop(grid.box(cell)), interior)


def read_board(image, grid):
    small = image.resize((grid.cols * 6, grid.rows * 6), Image.NEAREST, (grid.xs[0], grid.ys[0], grid.xs[-1], grid.ys[-1]))
    faces = dict((colour, count) for count, colour in small.getcolors(small.width * small.height)).get(FACE, 0)
    if faces < 0.3 * small.width * small.height:
        raise BoardCovered("A pop-up is covering the board.")
    return [[_read_tile(image, grid, (row, col)) for col in range(grid.cols)] for row in range(grid.rows)]


def read_counter(image):
    """Mines left according to the app, or None if the display is unreadable."""
    value = 0
    for index in range(3):
        left = COUNTER_LEFT + index * COUNTER_PITCH
        lit = "".join(name for name, (x, y) in SEGMENTS.items() if image.getpixel((left + x, y))[0] > 200)
        if lit not in SEGMENT_DIGITS:
            return None
        value = value * 10 + SEGMENT_DIGITS[lit]
    return value


def neighbours(cell, rows, cols):
    row, col = cell
    return {(r, c) for r in range(max(0, row - 1), min(rows, row + 2))
            for c in range(max(0, col - 1), min(cols, col + 2))} - {cell}


def _cells(board, value):
    return {(r, c) for r, row in enumerate(board) for c, tile in enumerate(row) if tile == value}


def _constraints(board):
    """Each open number as (hidden tiles around it, mines among them)."""
    hidden, flags = _cells(board, HIDDEN), _cells(board, FLAG)
    found = {}
    for r, row in enumerate(board):
        for c, tile in enumerate(row):
            if tile.isdigit():
                around = neighbours((r, c), len(board), len(row))
                _add(found, frozenset(around & hidden), int(tile) - len(around & flags))
    return found


def _add(constraints, cells, mines):
    if not 0 <= mines <= len(cells) or constraints.get(cells, mines) != mines:
        raise PhoneError("The board is inconsistent: a tile was misread or a flag is wrong.")
    if not cells or cells in constraints:
        return False
    constraints[cells] = mines
    return True


def solve(board, remaining=None):
    """Tiles that are certainly safe and certainly mines."""
    constraints = _constraints(board)
    hidden = _cells(board, HIDDEN)
    # The total only helps once it is small or decisive; before that it floods
    # the subset search with huge, useless sets.
    if remaining is not None and (len(hidden) <= 12 or remaining in (0, len(hidden))):
        _add(constraints, frozenset(hidden), remaining)

    queue = list(constraints)
    while queue and len(constraints) < MAX_CONSTRAINTS:
        current = queue.pop()
        for other in list(constraints):
            small, large = (current, other) if len(current) < len(other) else (other, current)
            if small < large:
                difference = large - small
                if _add(constraints, difference, constraints[large] - constraints[small]):
                    queue.append(difference)

    safe = {cell for cells, mines in constraints.items() if mines == 0 for cell in cells}
    mines = {cell for cells, count in constraints.items() if count == len(cells) for cell in cells}
    return safe, mines


def deduce(board, remaining=None):
    """Every tile that can be proved safe or a mine, following each proof to the next."""
    board = [row[:] for row in board]
    all_safe, all_mines = set(), set()
    while True:
        safe, mines = solve(board, remaining)
        all_safe |= safe
        all_mines |= mines
        if not mines:
            return all_safe, all_mines
        for row, col in mines:
            board[row][col] = FLAG
        if remaining is not None:
            remaining -= len(mines)


def _chances(board, remaining):
    """{hidden tile: chance that it is a mine}."""
    hidden, constraints = _cells(board, HIDDEN), _constraints(board)
    if remaining is not None:
        try:
            return odds.mine_chances(constraints, hidden, remaining)
        except ValueError:
            raise PhoneError("The board is inconsistent: a tile was misread or a flag is wrong.")
    # Without the mine counter only a rough estimate is possible.
    chances = dict.fromkeys(hidden, UNKNOWN_DENSITY)
    for cells, mines in constraints.items():
        chances.update({cell: max(chances[cell], mines / len(cells)) for cell in cells})
    return chances


def guess(board, chances, remaining, rng):
    """The best hidden tile to risk. In 3000 simulated Easy boards this won 80%."""
    def around(cell):
        return neighbours(cell, len(board), len(board[0]))

    if remaining is not None:
        layouts = odds.mine_layouts(_constraints(board), set(chances), remaining, MAX_LAYOUTS)
        ending = layouts and odds.best_ending(layouts, set(chances), around)
        if ending and ending[0]:
            return ending[0]

    def blank(cell):
        """Chance, roughly, that the tile has no mines around it and opens a whole area."""
        return math.prod(0 if board[r][c] == FLAG else 1 - chances.get((r, c), 0) for r, c in around(cell))

    lowest = min(chances.values())
    return max((blank(cell), -chance, rng.random(), cell)
               for cell, chance in chances.items() if chance <= lowest + 0.02)[3]


class TileCovered(PhoneError):
    """Something other than the board would receive the tap, so nothing was sent."""


class GamePhone(Phone):
    """A phone that only touches the screen where the Minesweeper board itself would receive it."""

    def __init__(self, link=None, **options):
        super().__init__(**options)
        self.link = link
        self._frame = 0

    def shell(self, command):
        return self.link.shell(command) if self.link else super().shell(command)

    @property
    def instant(self):
        """True if a whole batch lands before the app can change screens."""
        return self.link is not None

    def _clear_points(self, boxes):
        """A spot inside each tile that nothing covers, such as the Game Mode handle on the left edge."""
        self._guard(PACKAGE)
        windows = self.link.windows(MAX_CHECK_AGE) if self.link else self.shell("dumpsys input")
        points = []
        for left, top, right, bottom in boxes:
            y = (top + bottom) // 2
            for x in ((left + right) // 2, right - 12, left + 12):
                target = touch_target(windows, x, y)
                if target == BOARD_ACTIVITY:
                    points.append((x, y))
                    break
            else:
                raise TileCovered(f"Stopped: {target} covers the tile at ({left},{top}).")
        return points

    def reveal(self, boxes):
        points = self._clear_points(boxes)
        if self.link:
            self.link.tap_all(points)
        else:
            self.shell("; ".join(f"input tap {x} {y}" for x, y in points))

    def flag(self, boxes):
        for x, y in self._clear_points(boxes):
            if self.link:
                self.link.long_press(x, y, FLAG_HOLD)
            else:
                self.shell(f"input swipe {x} {y} {x} {y} {int(FLAG_HOLD * 1000)}")

    def won(self):
        return (self.focus()["app"] or "").startswith(WIN_ACTIVITY)

    def screenshot_image(self):
        return Image.open(io.BytesIO(self.screenshot())).convert("RGB")

    def image(self, wait=True):
        """The next video frame, or the current one if the screen is not changing."""
        if not self.link:
            return self.screenshot_image()
        self._frame, image = self.link.next_frame(self._frame, timeout=0.1 if wait else 0)
        return image.point(SNAP)


def _settled(board):
    """False while the app is still opening the tiles around a blank one."""
    rows, cols = len(board), len(board[0])
    return not any(board[r][c] == HIDDEN for cell in _cells(board, BLANK) for r, c in neighbours(cell, rows, cols))


def _waiting(board, moves):
    """Moves that do not show on the board yet."""
    return [(cell, action) for cell, action in moves
            if (board[cell[0]][cell[1]] != FLAG if action == "flag" else board[cell[0]][cell[1]] in (HIDDEN, FLAG))]


def _observe(game, grid, moves, timeout):
    """The board and mine counter once the moves show, or as they stand when the board stops changing."""
    deadline = time.monotonic() + timeout
    fewest, progressed = len(moves), time.monotonic()
    while True:
        late = time.monotonic() >= deadline
        image = game.image()
        try:
            board = read_board(image, grid)
            _constraints(board)
        except PhoneError:
            if late:
                raise
            continue
        waiting = len(_waiting(board, moves))
        if waiting < fewest:
            fewest, progressed = waiting, time.monotonic()
        done = not waiting or time.monotonic() - progressed > min(QUIET, timeout)
        if _cells(board, MINE) or late or _settled(board) and done:
            return board, read_counter(image)


def _ending(game, last, made, timeout):
    deadline = time.monotonic() + timeout
    while True:
        if game.won():
            return f"Won in {made} moves."
        if time.monotonic() >= deadline:
            return f"Stopped: a pop-up covers the board, so the game has probably ended. Last move: {last}."


def _plan(board, counter, known, rng, flags=False, instant=True):
    """(moves, note) to make before looking at the screen again. Adds proven mines to `known`."""
    view = [row[:] for row in board]
    for row, col in known:
        view[row][col] = FLAG
    remaining = None if counter is None else counter + len(_cells(board, FLAG)) - len(_cells(view, FLAG))
    safe, mines = deduce(view, remaining)
    known |= mines
    moves = [(cell, "flag") for cell in sorted(known) if flags and board[cell[0]][cell[1]] == HIDDEN]
    # Bottom first: if the last tile ends the game early, the remaining taps fall
    # on the upper half, where the win screen has no buttons.
    moves += [(cell, "reveal") for cell in sorted(safe, reverse=True)]
    if moves:
        left = len(_cells(view, HIDDEN)) - (remaining or 0)
        return (moves if instant or len(safe) < left else moves[:1]), "certain"
    if not _cells(view, HIDDEN) - mines:
        return [], "only mines are left"
    if safe or mines:
        return _plan(board, counter, known, rng, flags, instant)
    chances = _chances(view, remaining)
    if remaining is not None:
        known |= {cell for cell, chance in chances.items() if chance == 1}
        proved = sorted((cell for cell, chance in chances.items() if chance == 0), reverse=True)
        if proved:
            return [(cell, "reveal") for cell in (proved if instant else proved[:1])], "certain"
    cell = guess(view, chances, remaining, rng)
    return [(cell, "reveal")], f"guess, {chances[cell]:.0%} risk"


def play(game, grid, limit=None, flags=False, timeout=SETTLE_TIMEOUT, rng=random, log=print):
    """Play until the game ends, or for `limit` single moves."""
    known, moves, note = set(), [], ""
    made = stalled = 0
    while True:
        try:
            board, counter = _observe(game, grid, moves, timeout)
        except BoardCovered:
            (row, col), action = moves[-1] if moves else ((0, 0), "none")
            return _ending(game, f"{action} at row {row}, col {col} ({note})", made, timeout * 2)
        if _cells(board, MINE):
            return "Lost: a mine is showing."
        missed = _waiting(board, moves)
        stalled = stalled + 1 if missed and len(missed) == len(moves) else 0
        if stalled == 2:
            (row, col), action = missed[0]
            raise PhoneError(f"The {action} at row {row}, col {col} did not register.")
        if missed:
            log(f"     {len(missed)} of {len(moves)} moves did not register, trying again")
        if limit is not None and made >= limit:
            return f"Stopped after {made} moves."
        if not _cells(board, HIDDEN):
            return "Won: every tile is open or flagged."

        moves, note = _plan(board, counter, known, rng, flags, game.instant)
        if not moves:
            return f"Won in {made} moves."
        if limit is not None:
            moves = moves[:1]
        marks = [cell for cell, action in moves if action == "flag"]
        opens = [cell for cell, action in moves if action == "reveal"]
        if marks:
            game.flag([grid.box(cell) for cell in marks])
        if opens:
            game.reveal([grid.box(cell) for cell in opens])
        made += len(moves)
        detail = f" at {moves[0][0]}" if len(moves) == 1 else ""
        log(f"{made:4}  +{len(marks)} flagged, +{len(opens)} opened{detail} ({note})")


def race(game, grid, timeout=3, rng=random, log=print):
    """Play as fast as possible: tap whatever is proved safe on each frame, without waiting for the rest."""
    known, tapped = set(), {}
    bet, note, made, hidden, busy, covered = None, "", 0, None, False, None
    started = progressed = time.monotonic()
    while True:
        now = time.monotonic()
        if now - progressed > timeout:
            raise covered or PhoneError(f"The last taps did not register: {sorted(tapped)[:5]}.")
        try:
            image = game.image(wait=not busy)
            board = read_board(image, grid)
            if _cells(board, MINE):
                return f"Lost after {made} taps: a mine is showing. Last move: {note}."
            if not _settled(board):
                continue
            moves, reason = [], note
            if not (bet and board[bet[0]][bet[1]] == HIDDEN):
                bet = None
                if not _cells(board, HIDDEN) - known:
                    return f"Won in {made} taps and {now - started:.1f}s."
                moves, reason = _plan(board, read_counter(image), known, rng)
                if not moves:
                    return f"Won in {made} taps and {now - started:.1f}s."
        except BoardCovered:
            return _ending(game, note, made, timeout)
        except PhoneError:
            if now - progressed > timeout:
                raise
            busy = False
            continue

        if len(_cells(board, HIDDEN)) != hidden:
            hidden, progressed = len(_cells(board, HIDDEN)), now
        if reason != "certain" and moves:
            bet = moves[0][0]
            log(f"{now - started:5.2f}s  {reason} at {bet}")
        note = reason
        cells = [bet] if bet else [cell for cell, _ in moves]
        ready = [cell for cell in cells if now - tapped.get(cell, -1) > RETAP_AFTER]
        if ready:
            try:
                game.reveal([grid.box(cell) for cell in ready[:BURST]])
            except TileCovered as error:
                # The video lags the phone, so the board can still show after the win screen has replaced it.
                if game.won():
                    return f"Won in {made} taps and {now - started:.1f}s."
                covered, busy = error, False
                continue
            covered = None
            tapped.update(dict.fromkeys(ready[:BURST], now))
            made += len(ready[:BURST])
        busy = len(ready) > BURST


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--step", type=int, nargs="?", const=5, metavar="N",
                        help="make N moves (default 5), checking the board after each")
    parser.add_argument("--flags", action="store_true", help="also flag mines, which is slower and not needed to win")
    parser.add_argument("--slow", action="store_true", help="use plain adb instead of the live link")
    parser.add_argument("--read", action="store_true", help="print the board and planned moves without touching it")
    args = parser.parse_args()
    try:
        game = GamePhone()
        # A lossless screenshot pins down the tile edges; they stay put for the whole game.
        image = game.screenshot_image()
        grid = find_grid(image)
        if args.read:
            board = read_board(image, grid)
            print("\n".join(" ".join(row) for row in board))
            print(f"Mines left: {read_counter(image)}")
            moves, note = _plan(board, read_counter(image), set(), random, flags=True)
            for (row, col), action in moves:
                print(f"{action:6} row {row:2}, col {col:2}  ({note})")
        elif args.slow:
            print(play(game, grid, args.step, args.flags, timeout=4))
        else:
            with LiveLink(game.serial) as game.link:
                if args.step or args.flags:
                    print(play(game, grid, args.step, args.flags))
                else:
                    print(race(game, grid))
    except UnknownTile as error:
        path = "unknown_tile_{}_{}.png".format(*error.cell)
        error.crop.save(path)
        sys.exit(f"paused: {error}\nSaved {path}. Run again to resume once the tile is added.")
    except PhoneError as error:
        sys.exit(f"error: {error}")


if __name__ == "__main__":
    main()
