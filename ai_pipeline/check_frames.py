#!/usr/bin/env python3
"""Find 4x sprites whose cell takes in part of the white frame of their sheet: they show as white lines in the game.

Usage, after a build: python ai_pipeline/check_frames.py
Reads every `#ez` line, works out its templates and looks at the finished 8bpp sheets. Exits with 1 if a cell is wrong.
Adapted from slop/tools/check_frames.py of SLOPenGFX 2 High Res (Siupahc, GPL v2 or later).
"""
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
WHITE_SHARE = 0.9  # a row or column this white belongs to the frame
CALL_OR_BOX = re.compile(r"(\w+)\s*\(((?:[^()]|\([^()]*\))*)\)|\[([^\]]*)\]")
TEMPLATES = (re.compile(r"template (\w+)\s*\(([^)]*)\)\s*\{(.*?)\n\}", re.S), re.compile(r"template (\w+)\s*\(([^)]*)\)\s*\{([^\n}]*)\}"))
SHEET_LINE = re.compile(r'^\s*#ez alternative_sprites\s*\((\w+),[^"]*"\.\./([^"]+)"\s*\)\s*\{(.*)\}', re.M)


def split_arguments(text: str) -> list:
    """Split at the commas that are not inside parentheses."""
    arguments, depth, current = [], 0, ""
    for character in text:
        depth += (character == "(") - (character == ")")
        if character == "," and depth == 0:
            arguments.append(current.strip())
            current = ""
        else:
            current += character
    return [*arguments, current.strip()] if current.strip() else arguments


def calls_and_boxes(text: str):
    """(template name, arguments) of every call and (None, numbers) of every [box]."""
    for match in CALL_OR_BOX.finditer(re.sub(r"//[^\n]*", "", text)):
        yield (match[1], split_arguments(match[2])) if match[1] else (None, split_arguments(match[3]))


def evaluate(expression: str, variables: dict) -> int:
    """Whole-number arithmetic of NML; words such as NOCROP count as 0."""
    known = re.sub(r"[A-Za-z_]\w*", lambda word: str(variables.get(word[0], 0)), expression)
    if not re.fullmatch(r"[-\d+*/ ()]+", known):
        return 0
    return int(eval(known.replace("/", "//"), {"__builtins__": {}}))


def boxes(text: str, variables: dict, templates: dict):
    """x, y, width and height of every sprite of a block, templates worked out."""
    for name, arguments in calls_and_boxes(text):
        if name is None:
            if len(arguments) >= 4:
                yield tuple(evaluate(argument, variables) for argument in arguments[:4])
        elif name in templates:
            parameters, body = templates[name]
            values = [evaluate(argument, variables) for argument in arguments]
            yield from boxes(body, dict(zip(parameters, values)), templates)


def white_pixels_of(sheet: str) -> np.ndarray:
    with Image.open(ROOT / sheet) as image:
        return (np.asarray(image.convert("RGB")) == 255).all(2)


def main() -> None:
    Image.MAX_IMAGE_PIXELS = None
    sources = [*(ROOT / "templates").glob("*.pnml"), *(ROOT / "baseset").rglob("*.pnml")]
    text = "\n".join(source.read_text(encoding="utf-8") for source in sources)
    templates = {match[1]: (split_arguments(match[2]), match[3]) for pattern in TEMPLATES for match in pattern.finditer(text)}
    lines = [match.groups() for match in SHEET_LINE.finditer(text)]
    sheets = sorted({sheet for _, sheet, _ in lines})
    missing = [sheet for sheet in sheets if not (ROOT / sheet).is_file()]
    built = [sheet for sheet in sheets if sheet not in missing]
    with ThreadPoolExecutor(8) as pool:
        white_pixels = dict(zip(built, pool.map(white_pixels_of, built)))
    checked, wrong = set(), 0
    for block, sheet, body in lines:
        if sheet not in white_pixels:
            continue
        for left, top, width, height in boxes(body, {}, templates):
            cell = white_pixels[sheet][top:top + height, left:left + width]
            if not cell.size or (sheet, left, top) in checked:
                continue
            checked.add((sheet, left, top))
            rows, columns = np.flatnonzero(cell.mean(1) > WHITE_SHARE), np.flatnonzero(cell.mean(0) > WHITE_SHARE)
            if len(rows) or len(columns):
                wrong += 1
                print(f"{block}: {sheet} cell {left},{top} {width}x{height}: white rows {rows[:4].tolist()}, columns {columns[:4].tolist()}")
    for sheet in missing:
        print(f"not built: {sheet}")
    print(f"{len(checked)} cells of {len(white_pixels)} sheets checked, {wrong} wrong, {len(missing)} sheets not built")
    sys.exit(1 if wrong or missing or not checked else 0)


if __name__ == "__main__":
    main()
