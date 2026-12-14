"""CPscore color bands and supported full and half grades."""
from functools import lru_cache
from itertools import combinations_with_replacement, product
import json
from pathlib import Path
import re

REFERENCES = Path(__file__).resolve().parents[1] / "references"
SCALE = json.loads((REFERENCES / "difficulty-scale.json").read_text(encoding="utf-8"))
SCALE_ID = SCALE["id"]
BANDS = {band["level"]: band for band in SCALE["bands"]}
LEVELS = tuple(step / 2 if step % 2 else step // 2 for step in range(2, 2 * len(BANDS) + 1))
AXIS_MAX = 7


@lru_cache(maxsize=1)
def _reference_table():
    rubric = (REFERENCES / "rubric.md").read_text(encoding="utf-8")
    _, heading, rest = rubric.partition("### 全组合参考档\n")
    if not heading:
        raise ValueError("CPscore reference table heading is missing")
    axes = range(1, AXIS_MAX + 1)
    header, *rows = rest.strip().split("\n## ", 1)[0].splitlines()
    if [cell.strip() for cell in header.strip("|").split("|")[1:]] != [f"C={c}" for c in axes]:
        raise ValueError("Invalid CPscore implementation columns")
    base, specific = {}, {}
    for line in rows:
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not cells[0][:1].isdecimal():
            continue
        match = re.fullmatch(r"([0-9]{3})(?:（K=([0-9])）)?", cells[0])
        if not match:
            raise ValueError(f"Invalid CPscore row label: {cells[0]}")
        key = tuple(map(int, match[1]))
        row = tuple(map(float, cells[1:]))
        table = base
        if match[2]:
            k = int(match[2])
            if key not in base or k not in key:
                raise ValueError(f"Invalid K-specific row: {cells[0]}")
            table, key = specific, (key, k)
        if key in table or len(row) != AXIS_MAX or any(level not in LEVELS for level in row):
            raise ValueError(f"Invalid CPscore reference row KTR={cells[0]}")
        table[key] = row
    if set(base) != set(combinations_with_replacement(axes, 3)):
        raise ValueError("CPscore reference table must cover all sorted K/T/R triples")
    table = {}
    for k, t, r in product(axes, repeat=3):
        key = tuple(sorted((k, t, r)))
        table[k, t, r] = specific.get((key, k), base[key])
    return table


def _scores(scores):
    values = tuple(scores[axis] for axis in "KTRC")
    if any(type(value) is not int or not 0 <= value <= AXIS_MAX for value in values):
        raise ValueError(f"Expected integer K/T/R/C scores in 0..{AXIS_MAX}")
    return values


def minimum_level(scores):
    """Read each single-axis floor from the table with the other axes at 1."""
    k, t, r, c = _scores(scores)
    table = _reference_table()
    return max(table[k or 1, 1, 1][0], table[1, max(1, t, r), 1][0], table[1, 1, 1][(c or 1) - 1])


def reference_range(scores):
    """Keep the original K for each combination of unknown endpoints."""
    choices = [(value,) if value else (1, AXIS_MAX) for value in _scores(scores)]
    table = _reference_table()
    levels = [table[k, t, r][c - 1] for k, t, r, c in product(*choices)]
    return [min(levels), max(levels)]


def level_bands(level):
    if type(level) not in (int, float) or level not in LEVELS:
        raise ValueError(f"Invalid CPscore difficulty level: {level}")
    low = int(level)
    return (BANDS[low],) if low == level else (BANDS[low], BANDS[low + 1])


def level_label(level):
    bands = level_bands(level)
    names = "/".join(band["symbol"] for band in bands)
    return names + ("档" if len(bands) == 1 else "半档")


def level_svg(level):
    bands = level_bands(level)
    first = bands[0]["hex"]
    if len(bands) == 1:
        defs, fill = "", first
    else:
        second = bands[1]["hex"]
        defs = (
            '<defs><linearGradient id="grade" x1="0%" x2="100%" y1="0%" y2="0%">'
            f'<stop offset="50%" stop-color="{first}"/>'
            f'<stop offset="50%" stop-color="{second}"/>'
            '</linearGradient></defs>'
        )
        fill = "url(#grade)"
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" role="img">'
            f'<title>{level_label(level)} ({level:g})</title>{defs}'
            f'<circle cx="12" cy="12" r="10.5" fill="{fill}" stroke="#394353"/></svg>\n')
