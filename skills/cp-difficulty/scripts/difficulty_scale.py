"""CPscore color bands and supported full and half grades."""
import json
from pathlib import Path

SCALE = json.loads((Path(__file__).resolve().parents[1] / "references/difficulty-scale.json").read_text(
    encoding="utf-8"))
SCALE_ID = SCALE["id"]
BANDS = {band["level"]: band for band in SCALE["bands"]}
LEVELS = tuple(step / 2 if step % 2 else step // 2 for step in range(2, 2 * len(BANDS) + 1))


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
