"""Exact mine chances and perfect endings for a Minesweeper position."""

from functools import lru_cache
from math import comb


def _components(constraints):
    """Split the rules into groups that share no tiles, so each can be counted alone."""
    groups = []
    for cells, mines in constraints.items():
        tiles, rules = set(cells), [(cells, mines)]
        separate = []
        for other_tiles, other_rules in groups:
            if tiles & other_tiles:
                tiles |= other_tiles
                rules += other_rules
            else:
                separate.append((other_tiles, other_rules))
        groups = separate + [(tiles, rules)]
    return groups


def _count(tiles, rules):
    """{mines used: (layouts, layouts weighted by the mines in each block)} and the blocks.

    Tiles that appear in exactly the same rules are interchangeable, so they are
    counted together as one block instead of one by one.
    """
    blocks = {}
    for tile in tiles:
        blocks.setdefault(tuple(i for i, (cells, _) in enumerate(rules) if tile in cells), []).append(tile)
    # Neighbouring blocks share rules; keeping them adjacent lets rules finish early and the cache hit often.
    order = sorted(blocks.items(), key=lambda item: min(item[1]))
    last_use = {rule: position for position, (used, _) in enumerate(order) for rule in used}

    @lru_cache(maxsize=None)
    def count(position, left):
        if position == len(order):
            return {0: (1, ())}
        used, members = order[position]
        result = {}
        for mines in range(min([len(members)] + [left[rule] for rule in used]) + 1):
            after = tuple(value - mines if rule in used else value for rule, value in enumerate(left))
            if any(after[rule] for rule in used if last_use[rule] == position):
                continue
            ways = comb(len(members), mines)
            for total, (layouts, weighted) in count(position + 1, after).items():
                old_layouts, old_weighted = result.get(total + mines, (0, (0,) * (len(order) - position)))
                added = (layouts * ways * mines, *(value * ways for value in weighted))
                result[total + mines] = (old_layouts + layouts * ways,
                                         tuple(a + b for a, b in zip(old_weighted, added)))
        return result

    return count(0, tuple(mines for _, mines in rules)), [members for _, members in order]


def _combine(left, right):
    result = {}
    for a, x in left.items():
        for b, y in right.items():
            result[a + b] = result.get(a + b, 0) + x * y
    return result


def mine_chances(constraints, hidden, remaining):
    """{tile: chance that it is a mine} over every layout that fits the numbers and the mine count."""
    parts = [_count(tiles, rules) for tiles, rules in _components(constraints)]
    free = hidden - {tile for _, blocks in parts for members in blocks for tile in members}
    totals = [{mines: layouts for mines, (layouts, _) in counts.items()} for counts, _ in parts]

    everything = {0: 1}
    for total in totals:
        everything = _combine(everything, total)

    def free_ways(mines, tiles=len(free)):
        return comb(tiles, mines) if 0 <= mines <= tiles else 0

    layouts = sum(count * free_ways(remaining - mines) for mines, count in everything.items())
    if not layouts:
        raise ValueError("No mine layout fits this board.")

    chances = {}
    for index, (counts, blocks) in enumerate(parts):
        others = {0: 1}
        for position, total in enumerate(totals):
            if position != index:
                others = _combine(others, total)
        weighted = [0] * len(blocks)
        for mines, (_, per_block) in counts.items():
            ways = sum(count * free_ways(remaining - mines - other) for other, count in others.items())
            for block, value in enumerate(per_block):
                weighted[block] += value * ways
        for members, value in zip(blocks, weighted):
            chances.update(dict.fromkeys(members, value / (len(members) * layouts)))
    if free:
        mines = sum(count * free_ways(remaining - used) * (remaining - used) for used, count in everything.items())
        chances.update(dict.fromkeys(free, mines / (len(free) * layouts)))
    return chances


def mine_layouts(constraints, hidden, remaining, limit):
    """Every possible set of mines, or None if there are more than `limit` or they take too long to list."""
    rules = list(constraints.items())
    edge = sorted({tile for cells, _ in rules for tile in cells})
    tiles = edge + sorted(hidden - set(edge))
    touching = [[i for i, (cells, _) in enumerate(rules) if tile in cells] for tile in tiles]
    needed, room = [mines for _, mines in rules], [len(cells) for cells, _ in rules]
    found, steps = [], 0

    def place(position, left, mines):
        nonlocal steps
        steps += 1
        if steps > 60_000 or len(found) > limit:
            return False
        if not 0 <= left <= len(tiles) - position:
            return True
        if position == len(tiles):
            found.append(frozenset(mines))
            return True
        for mine in (1, 0):
            for rule in touching[position]:
                needed[rule] -= mine
                room[rule] -= 1
            fits = all(0 <= needed[rule] <= room[rule] for rule in touching[position])
            finished = not fits or place(position + 1, left - mine, mines + [tiles[position]] * mine)
            for rule in touching[position]:
                needed[rule] += mine
                room[rule] += 1
            if not finished:
                return False
        return True

    return found if place(0, remaining, []) and len(found) <= limit else None


def best_ending(layouts, hidden, neighbours, budget=3000):
    """(tile, layouts won from it) under perfect play, or None if the search exceeds `budget` positions."""
    cache = {}

    class TooLong(Exception):
        pass

    def search(possible, opened):
        if len(possible) == 1:
            return None, 1
        if (possible, opened) in cache:
            return cache[possible, opened]
        if len(cache) >= budget:
            raise TooLong
        mines = {}
        for index in possible:
            for tile in layouts[index]:
                mines[tile] = mines.get(tile, 0) + 1
        best, won = None, 0
        for lost, tile in sorted((mines.get(tile, 0), tile) for tile in hidden - opened):
            if len(possible) - lost <= won:
                break  # Even winning every surviving layout would not beat the best so far.
            outcomes = {}
            for index in possible:
                if tile not in layouts[index]:
                    outcomes.setdefault(len(neighbours(tile) & layouts[index]), []).append(index)
            if not lost and len(outcomes) == 1:
                continue  # Safe, but it reveals nothing.
            wins = sum(search(frozenset(part), opened | {tile})[1] for part in outcomes.values())
            if wins > won:
                best, won = tile, wins
        cache[possible, opened] = best, won
        return best, won

    try:
        return search(frozenset(range(len(layouts))), frozenset())
    except TooLong:
        return None
