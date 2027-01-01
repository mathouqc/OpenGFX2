"""Loaded vehicles are the empty vehicle with a layer of cargo on top, so that both are always the same vehicle.

A block with `"load_of": "<empty block>"` in its batch has a layer in ai_pipeline/cargo/<block>.png. Three rows, one column per view:
the cargo (transparent elsewhere, also where a post or the cab stands in front of it), the palette mask of the cargo, and the
empty vehicle it was made for. batch.py makes the layer and puts the vehicle together; check_sprites.py checks that it is so.
"""
import json
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage

ROOT = Path(__file__).resolve().parent.parent
FOLDER = ROOT / "ai_pipeline/cargo"
BATCHES = ROOT / "ai_pipeline/batches"
BACKGROUND = (0, 0, 255)
VISIBLE_DIFFERENCE = 40      # of one colour channel, between the empty and the loaded drawing
SLIGHT_DIFFERENCE = 8        # the same inside a heap: black coal in front of a dark wall
LARGEST_SHIFT = 4            # 4x pixels, between the two drawings
CARGO_REACH = 12             # 4x pixels: how far the drawn cargo may stick out of that of the 1x
SMALLEST_PART = 40           # 4x pixels: smaller differences are noise of the drawing
BORDER = 3                   # 4x pixels around the cargo where the vehicle must stay as it was
LARGEST_BORDER_CHANGE = 12   # 4x pixels in one piece


def loads() -> dict:
    """{loaded block: empty block} of all batches."""
    blocks = {}
    for path in sorted(BATCHES.glob("*.json")):
        for block, description in json.loads(path.read_text(encoding="utf-8"))["blocks"].items():
            if "load_of" in description:
                blocks[block] = description["load_of"]
    return blocks


def differs(one: np.ndarray, other: np.ndarray, least: int = VISIBLE_DIFFERENCE) -> np.ndarray:
    return np.abs(one.astype(int) - other.astype(int)).max(-1) > least


def shifted(picture: np.ndarray, down: int, right: int, filling) -> np.ndarray:
    height, width = picture.shape[:2]
    result = np.empty_like(picture)
    result[:] = filling
    result[max(0, down):height + min(0, down), max(0, right):width + min(0, right)] = \
        picture[max(0, -down):height + min(0, -down), max(0, -right):width + min(0, -right)]
    return result


def cut_cargo(empty: np.ndarray, loaded: np.ndarray, mask: np.ndarray, area: np.ndarray, left_out: list = (), added: list = (), heap: bool = False) -> tuple:
    """The cargo of a loaded drawing: (colours, palette mask, where it is). `area` is where the 1x has its cargo, at the size of the 4x;
    `left_out` are rectangles [x, y, width, height] that belong to the vehicle, `added` are rectangles that are all cargo.
    A `heap` (coal, ore, grain) has no holes, and slight differences are cargo too."""
    allowed = ndimage.binary_dilation(area, np.ones((3, 3)), iterations=CARGO_REACH)
    steps = range(-LARGEST_SHIFT, LARGEST_SHIFT + 1)
    down, right = min(  # the drawings may lie a little apart. Compare all of them: outside a large cargo hardly any vehicle is left
        ((down, right) for down in steps for right in steps),
        key=lambda step: (differs(empty, shifted(loaded, *step, BACKGROUND)).sum(), abs(step[0]) + abs(step[1])),
    )
    loaded, mask = shifted(loaded, down, right, BACKGROUND), shifted(mask, down, right, 0)
    solid = (loaded != BACKGROUND).any(2)
    found = differs(empty, loaded, SLIGHT_DIFFERENCE if heap else VISIBLE_DIFFERENCE) & allowed & solid
    for left, top, width, height in left_out:
        found[top:top + height, left:left + width] = False
    found = ndimage.binary_opening(found, np.ones((2, 2)))
    parts, count = ndimage.label(found, np.ones((3, 3)))
    sizes = ndimage.sum_labels(found, parts, range(count + 1))
    kept = [part for part in range(1, count + 1) if sizes[part] >= SMALLEST_PART and (parts == part)[area].any()]
    cargo = ndimage.binary_closing(np.pad(np.isin(parts, kept), 2), np.ones((3, 3)))[2:-2, 2:-2] & solid
    if heap:
        cargo = ndimage.binary_fill_holes(ndimage.binary_closing(np.pad(cargo, 4), np.ones((3, 3)), iterations=2))[4:-4, 4:-4] & solid
    for left, top, width, height in added:
        cargo[top:top + height, left:left + width] = solid[top:top + height, left:left + width]
    return loaded, mask, cargo


def save_layer(path: Path, views: list) -> None:
    """views: (colours, palette mask, where the cargo is, empty vehicle) of every view."""
    width, height = sum(view[0].shape[1] for view in views), max(view[0].shape[0] for view in views)
    layer = np.zeros((height * 3, width, 4), np.uint8)
    left = 0
    for colours, mask, cargo, empty in views:
        rows, columns = cargo.shape
        for row, picture in enumerate((colours, np.repeat(mask[..., None], 3, 2))):
            layer[row * height:row * height + rows, left:left + columns][cargo] = np.dstack([picture, np.full(cargo.shape, 255, np.uint8)])[cargo]
        layer[2 * height:2 * height + rows, left:left + columns] = np.dstack([empty, np.full(cargo.shape, 255, np.uint8)])
        left += columns
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(layer).save(path)


def load_layer(path: Path, sizes: list) -> list:
    """What save_layer wrote, for views of these sizes (width, height)."""
    layer = np.array(Image.open(path).convert("RGBA"))
    height = max(rows for _, rows in sizes)
    if layer.shape[:2] != (height * 3, sum(columns for columns, _ in sizes)):
        raise ValueError(f"{path.name} does not have the size of the sprites: ingest the block again")
    views, left = [], 0
    for columns, rows in sizes:
        colours, mask, empty = (layer[row * height:row * height + rows, left:left + columns] for row in range(3))
        views.append((colours[..., :3], mask[..., 0], colours[..., 3] > 0, empty[..., :3]))
        left += columns
    return views


def put_on(empty: np.ndarray, empty_mask: np.ndarray, view: tuple) -> tuple:
    """The loaded vehicle and its palette mask."""
    colours, mask, cargo, _ = view
    return np.where(cargo[..., None], colours, empty), np.where(cargo, mask, empty_mask)


def moved_away(empty: np.ndarray, view: tuple) -> bool:
    """Whether the vehicle changed right around its cargo, which may then float, or leave a gap at the cab."""
    _, _, cargo, before = view
    border = ndimage.binary_dilation(cargo, np.ones((3, 3)), iterations=BORDER) & ~cargo
    parts, count = ndimage.label(differs(empty, before) & border, np.ones((3, 3)))
    return count > 0 and int(np.bincount(parts.ravel())[1:].max()) > LARGEST_BORDER_CHANGE
