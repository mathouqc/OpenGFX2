#!/usr/bin/env python3
"""Look for defects in finished 4x sprites, before anybody reviews them.

    python ai_pipeline/check_sprites.py                          the blocks of this branch that still wait for a review
    python ai_pipeline/check_sprites.py spr3532 spr3540          these blocks
    python ai_pipeline/check_sprites.py spr3532 --pictures DIR   and draw them, 1x above 4x, in blue and in red
    python ai_pipeline/check_sprites.py spr3092 --accept spr3092:direction   after a look at it shows that it is right

Exits with 1 if a block fails. It cannot tell whether a vehicle is beautiful, nor whether its wheels are right: look at the pictures.
"""
import argparse
import base64
import io
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "graphics")]
from ai_pipeline import cargo  # noqa: E402
from ai_pipeline.check_frames import WHITE_SHARE  # noqa: E402
from ai_pipeline.ingest_turnaround import tight_bbox  # noqa: E402
from ai_pipeline.review_server import SpriteCatalog, source_sheet  # noqa: E402

FIRST_COLOUR, SECOND_COLOUR, ANIMATED = range(198, 206), range(80, 88), range(227, 255)
MINIMUM_OVERLAP = 0.78
STRAY_SHARE = 0.05           # outside vehicles, instead of the overlap: thin things (signals, fences, tracks) overlap badly even when they are right
WIDTH_TOLERANCE = 0.07       # of the width of the 1x sprite, or one pixel of the 1x
COLOUR_SHARE_TOLERANCE = 0.2 # of the sprite; official vehicles stay below 0.1
DIRECTION_MARGIN = -0.03     # official vehicles stay above 0.09; the known false alarm (spr3092, a bus) is at -0.04
UNPAINTED_SHARE = 0.04       # of the sprite: scattered pixels at the edges of the paint stay below
FEW_PIXELS = 40              # 4x pixels: fewer do not count as a leak
GROUND = (74, 120, 40)
NEVER_RECOLOURED = ("Water", "Terrain", "Tunnels", "Param Variants - Terrain", "Logos")  # these indices are only shades there
PICTURE_SIDE = 2800          # a picture larger than this cannot be read


class Sprite:
    """Colours, indices and outlines of one sprite, as the review page shows them."""

    def __init__(self, catalog: SpriteCatalog, uid: str, number: int):
        payload = catalog.get_sprite_payload(uid, number)
        self.overlap = payload["diagnostics"]["iou"]
        self.colour_gap = payload["diagnostics"]["colour_gap"]
        self.old = self._array(payload, "orig_idx_b64", (payload["orig_h"], payload["orig_w"]))
        self.old_colours = catalog.palette_rgb[self.old]
        shape = (payload["hd_h"], payload["hd_w"])
        self.indices = None
        if "hd_mask_idx_b64" in payload:
            self.indices = self._array(payload, "hd_mask_idx_b64", shape)
            self.brightness = self._array(payload, "hd_rm_val_b64", shape).astype(float)
            self.solid = (self.indices != 0) & (self._array(payload, "hd_rm_alpha_b64", shape) > 0)
            self.colours = self.recoloured(catalog.palette_rgb)
        else:
            picture = np.array(Image.open(io.BytesIO(base64.b64decode(payload["hd_rgba_png_b64"]))))
            self.solid, self.colours = picture[:, :, 3] > 0, picture[:, :, :3].astype(float)
        self.animated_overlay = "hd_overlay_idx_b64" in payload and payload["diagnostics"]["hd_has_anim"]
        self.old_solid = self.old != 0

    @staticmethod
    def _array(payload: dict, key: str, shape: tuple) -> np.ndarray:
        return np.frombuffer(base64.b64decode(payload[key]), np.uint8).reshape(shape)

    def recoloured(self, palette: np.ndarray) -> np.ndarray:
        colours = palette[self.indices]
        strongest = colours.max(2)
        wanted = np.clip(strongest + self.brightness - 128, 0, 255)
        return np.where(strongest[..., None] > 0, colours * (wanted / np.maximum(strongest, 1))[..., None], wanted[..., None])

    def shrunk(self) -> tuple:
        """The 4x at the size of the 1x: its colours, and the pixels it covers at least by half."""
        height, width = min(self.old.shape[0], self.solid.shape[0] // 4), min(self.old.shape[1], self.solid.shape[1] // 4)
        solid, colours = self.solid[:height * 4, :width * 4], self.colours[:height * 4, :width * 4]
        covered = solid.reshape(height, 4, width, 4).sum((1, 3))
        total = (colours * solid[..., None]).reshape(height, 4, width, 4, 3).sum((1, 3))
        return total / np.maximum(covered, 1)[..., None], covered >= 8

    def share(self, indices: np.ndarray, solid: np.ndarray, wanted: range) -> float:
        return float(((indices >= wanted[0]) & (indices <= wanted[-1]) & solid).sum() / max(1, solid.sum()))


def likeness(old: Sprite, new: Sprite) -> float:
    """How well the colours of a 4x lie where those of a 1x are, from -1 to 1."""
    colours, solid = new.shrunk()
    height, width = min(old.old.shape[0], solid.shape[0]), min(old.old.shape[1], solid.shape[1])
    shared = old.old_solid[:height, :width] & solid[:height, :width]
    if shared.sum() < 20:
        return 0.0
    before, after = old.old_colours[:height, :width][shared], colours[:height, :width][shared]
    before, after = before - before.mean(0), after - after.mean(0)
    return float((before * after).sum() / np.sqrt((before ** 2).sum() * (after ** 2).sum() + 1e-9))


def blue_paint(cell: np.ndarray) -> np.ndarray:
    """Pixels of a source sheet that are clearly blue, light or dark; glass and steel are nearly neutral."""
    red, green, blue = (cell[..., channel].astype(int) for channel in range(3))
    background = (red == 0) & (green == 0) & (blue == 255)
    return ~background & (blue - red >= 50) & (blue - green >= 10) & (blue - red >= 0.3 * blue)


def width_of(solid: np.ndarray) -> int:
    columns = np.flatnonzero(solid.any(0))
    return int(columns[-1] - columns[0] + 1) if len(columns) else 0


def grown(solid: np.ndarray, distance: int) -> np.ndarray:
    """Pixels at most this far from a solid one, straight or diagonally."""
    sums = np.pad(np.pad(solid, distance).astype(np.int32), ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    side = 2 * distance + 1
    return (sums[side:, side:] - sums[:-side, side:] - sums[side:, :-side] + sums[:-side, :-side]) > 0


def stray_share(sprite: Sprite) -> float:
    """Part of the 1x and the 4x that lies more than one pixel of the 1x away from the other one."""
    old, new = enlarged_outline(sprite), sprite.solid
    stray = (new & ~grown(old, 4)).sum() + (old & ~grown(new, 4)).sum()
    return float(stray / (old | new).sum())


def check_sprite(sprite: Sprite, category: str = "Vehicles") -> list:
    """(kind, what is wrong) for one sprite."""
    vehicle = category.startswith("Vehicles")
    if not sprite.old_solid.any():
        return []
    if not sprite.solid.any():
        return [("empty", "nothing in the 4x")]
    found = []
    height, width = (side // 4 * 4 for side in sprite.solid.shape)
    blocks = np.where(sprite.solid[..., None], sprite.colours, -1)[:height, :width].reshape(height // 4, 4, width // 4, 4, 3)
    drawn = blocks.max((1, 3, 4)) >= 0
    if drawn.sum() > 20 and (np.ptp(blocks, axis=(1, 3)).max(2) < 1)[drawn].mean() > 0.98:
        found.append(("enlarged", "only the 1x enlarged"))
    if vehicle and sprite.overlap < MINIMUM_OVERLAP:
        found.append(("outline", f"IoU {sprite.overlap:.2f}"))
    if not vehicle and stray_share(sprite) > STRAY_SHARE:
        found.append(("outline", f"{stray_share(sprite):.0%} lies away from the outline of the 1x"))
    new_width, old_width = width_of(sprite.solid), width_of(sprite.old_solid) * 4
    if vehicle and abs(new_width - old_width) > max(4, WIDTH_TOLERANCE * old_width):
        found.append(("size", f"{new_width / old_width:.0%} of the width of the 1x"))
    white = (sprite.colours >= 254.5).all(2) & sprite.solid
    if (white.mean(1) > WHITE_SHARE).any() or (white.mean(0) > WHITE_SHARE).any():
        found.append(("frame", "white line of the sheet"))
    if category.startswith(NEVER_RECOLOURED):
        return found
    if sprite.indices is None:
        for name, wanted in (("company", FIRST_COLOUR), ("animated", ANIMATED)):
            if sprite.share(sprite.old, sprite.old_solid, wanted) > 0.02 and not (name == "animated" and sprite.animated_overlay):
                found.append((name, "the 1x has such colours, the 4x has no mask"))
        return found
    difference = sprite.share(sprite.indices, sprite.solid, FIRST_COLOUR) - sprite.share(sprite.old, sprite.old_solid, FIRST_COLOUR)
    if abs(difference) > COLOUR_SHARE_TOLERANCE:
        found.append(("company", f"{difference:+.0%} of the sprite takes the company colour"))
    for name, wanted in (("company", FIRST_COLOUR), ("second", SECOND_COLOUR), ("animated", ANIMATED)):
        if name == "second" and vehicle:  # OpenTTD recolours it for "2CC" vehicles only, and the base game has none
            continue
        before = sprite.share(sprite.old, sprite.old_solid, wanted)
        after = int(sprite.share(sprite.indices, sprite.solid, wanted) * sprite.solid.sum() + 0.5)
        if after >= FEW_PIXELS and not before:
            found.append((name, f"{after} pixels, none in the 1x"))
        elif before > 0.02 and not after:
            found.append((name, "in the 1x, missing in the 4x"))
    return found


def enclosed(empty: np.ndarray) -> np.ndarray:
    """The empty pixels that do not reach the edge of the cell."""
    return empty & ndimage.binary_fill_holes(~empty)


def check_source(catalog: SpriteCatalog, item: dict, number: int, sprite: Sprite) -> list:
    """Compare the sprite with the source sheet it was made from."""
    if sprite.indices is None or item["boxes_4x"][number].get("png"):
        return []
    sheet = catalog._open_image_cached(source_sheet(item["hd_png"]))
    box = item["boxes_4x"][number]
    if sheet is None or sheet.mode not in ("RGB", "P"):
        return []
    cell = np.array(sheet.crop((box["x"], box["y"], box["x"] + box["w"], box["y"] + box["h"])).convert("RGB")).astype(int)
    if cell.shape[:2] != sprite.solid.shape:
        return []
    solid = (cell != (0, 0, 255)).any(2)
    red, green, blue = cell[..., 0], cell[..., 1], cell[..., 2]
    found = []
    near_magic = (blue > 215) & (red < 25) & (green < 25)
    unpainted = int((blue_paint(cell) & sprite.solid & ((sprite.indices < 198) | (sprite.indices > 205))).sum())
    if item["category"].startswith("Vehicles") and unpainted > max(FEW_PIXELS, UNPAINTED_SHARE * solid.sum()) and sprite.share(sprite.old, sprite.old_solid, FIRST_COLOUR):
        found.append(("company", f"{unpainted} blue pixels do not take the company colour"))
    # Almost magic blue turns transparent in the build: harmless around a sprite, a hole inside it.
    lost = int((solid & ~sprite.solid & (~near_magic | enclosed(~sprite.solid))).sum())
    extra = int((sprite.solid & ~solid).sum())
    if lost > 4 or extra > FEW_PIXELS:
        found.append(("holes", f"{lost} pixels of the source are transparent, {extra} are new" + (": build again" if lost + extra > 50 else "")))
    if (solid & (green > 200) & (red < 90) & (blue < 90)).sum() > 4:
        found.append(("fringe", "leftover of the green background"))
    if (sprite.solid & near_magic).sum() > max(8, 0.02 * solid.sum()):
        found.append(("fringe", "leftover of the magic blue"))
    return found


def source_cells(catalog: SpriteCatalog, uid: str) -> list:
    """(colours, palette mask) of every sprite of a block in its source sheets."""
    item = catalog.items[uid]
    source = source_sheet(item["hd_png"])
    sheet, mask = np.array(catalog._open_image_cached(source).convert("RGB")), np.array(catalog._open_image_cached(source.replace("_32bpp.png", "_palmask.png")))
    areas = [(slice(box["y"], box["y"] + box["h"]), slice(box["x"], box["x"] + box["w"])) for box in item["boxes_4x"]]
    return [(sheet[area], mask[area]) for area in areas]


def check_load(catalog: SpriteCatalog, uid: str) -> list:
    """A loaded vehicle must be exactly its empty version with the cargo on top."""
    block = catalog.items[uid]["block_id"]
    empty = cargo.loads().get(block)
    path = cargo.FOLDER / f"{block}.png"
    if empty is None:
        return []
    if not path.is_file():
        return [f"no {path.name} in ai_pipeline/cargo: ingest the block"]
    empty_uid = next(other for other, item in catalog.items.items() if item["block_id"] == empty)
    loaded_cells, empty_cells = source_cells(catalog, uid), source_cells(catalog, empty_uid)
    try:
        views = cargo.load_layer(path, [(mask.shape[1], mask.shape[0]) for _, mask in loaded_cells])
    except ValueError as error:
        return [str(error)]
    found = []
    for number, ((colours, mask), (empty_colours, empty_mask), view) in enumerate(zip(loaded_cells, empty_cells, views), 1):
        wanted_colours, wanted_mask = cargo.put_on(empty_colours, empty_mask, view)
        if (wanted_colours != colours).any() or (wanted_mask != mask).any():
            found.append(f"sprite {number}: not the vehicle of {empty}, ingest or paint that one again")
        elif cargo.moved_away(empty_colours, view):
            found.append(f"sprite {number}: {empty} changed next to the cargo, look whether it still fits")
    return found


def check_block(catalog: SpriteCatalog, uid: str) -> tuple:
    """(sprites, {kind: messages}) of one block."""
    item = catalog.items[uid]
    sprites = [Sprite(catalog, uid, number) for number in range(item["sprite_count"])]
    problems = {}
    for number, sprite in enumerate(sprites):
        for kind, message in check_sprite(sprite, item["category"]) + check_source(catalog, item, number, sprite):
            problems.setdefault(kind, []).append(f"sprite {number + 1}: {message}")
    wrong_load = check_load(catalog, uid)
    if wrong_load:
        problems["cargo"] = wrong_load
    if item["category"].startswith("Vehicles") and len(sprites) == 8:
        for number in range(4):
            one, other = sprites[number], sprites[number + 4]
            margin = (likeness(one, one) + likeness(other, other) - likeness(one, other) - likeness(other, one)) / 2
            if margin < DIRECTION_MARGIN:
                problems.setdefault("direction", []).append(f"sprites {number + 1} and {number + 5}: front and rear may be swapped")
    return sprites, problems


def enlarged_outline(sprite: Sprite) -> np.ndarray:
    """Pixels of the 1x at the size of the 4x."""
    height, width = sprite.solid.shape
    return np.array(Image.fromarray(sprite.old_solid).resize((width, height), Image.Resampling.NEAREST))


def draw_block(name: str, subject: str, sprites: list, palette_rgb: np.ndarray, red_ramp: list, folder: Path) -> None:
    """1x above 4x, in the default blue and in red, twice as large as in the game. Large blocks take several pictures."""
    red = np.arange(256)
    red[198:206] = red_ramp
    outlines = [tight_bbox(sprite.solid | enlarged_outline(sprite)) for sprite in sprites]
    width = max(right - left for left, _, right, _ in outlines) * 2 + 8
    height = max(bottom - top for _, top, _, bottom in outlines) * 2 + 8
    columns = min(len(sprites), 8 if len(sprites) == 8 else max(1, PICTURE_SIDE // width))
    lines = max(1, PICTURE_SIDE // (height * 4 + 14))
    for old_picture in folder.glob(f"{name}_part*.png"):
        old_picture.unlink()
    pages = range(0, len(sprites), columns * lines)
    for page, first in enumerate(pages, 1):
        shown = list(zip(sprites, outlines))[first:first + columns * lines]
        board = Image.new("RGB", (columns * width, -(-len(shown) // columns) * (height * 4 + 14) + 20), GROUND)
        pencil = ImageDraw.Draw(board)
        pencil.text((6, 4), f"{name}  {subject.replace(chr(0x2014), '-')}", fill="white")
        for number, (sprite, outline) in enumerate(shown):
            left, top = number % columns * width + 4, 20 + number // columns * (height * 4 + 14)
            pencil.text((left, top), str(first + number + 1), fill="white")
            size = (sprite.solid.shape[1] * 2, sprite.solid.shape[0] * 2)
            for place, mapping in enumerate((np.arange(256), red)):
                palette = palette_rgb[mapping]
                colours = sprite.colours if sprite.indices is None else sprite.recoloured(palette)
                old, new = palette[sprite.old].copy(), colours.copy()
                old[~sprite.old_solid] = new[~sprite.solid] = GROUND
                for step, picture in enumerate((old, new)):
                    enlarged = Image.fromarray(np.clip(picture, 0, 255).astype(np.uint8)).resize(size, Image.Resampling.NEAREST)
                    board.paste(enlarged.crop([side * 2 for side in outline]), (left, top + 14 + (place * 2 + step) * height))
        board.save(folder / (f"{name}.png" if len(pages) == 1 else f"{name}_part{page}.png"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("blocks", nargs="*")
    parser.add_argument("--reviews-file", default=str(ROOT / "ai_pipeline/reviews.json"))
    parser.add_argument("--pictures", type=Path, help="folder for the pictures")
    parser.add_argument("--accept", action="append", default=[], metavar="BLOCK:KIND", help="a problem that you looked at and that is right")
    options = parser.parse_args()
    catalog = SpriteCatalog(Path(options.reviews_file))
    if options.blocks:
        uids = [uid for uid, item in catalog.items.items() if item["block_id"] in options.blocks]
        unknown = set(options.blocks) - {catalog.items[uid]["block_id"] for uid in uids}
        if unknown:
            sys.exit(f"Not wired in 4x: {', '.join(sorted(unknown))}")
    else:
        uids = [uid for uid in catalog.items if catalog.to_look_at(uid) and catalog.review_of(uid)[0].get("status") != "approved"]
    if options.pictures:
        options.pictures.mkdir(parents=True, exist_ok=True)
    failed = 0

    def work(uid: str) -> tuple:
        try:
            sprites, problems = check_block(catalog, uid)
        except Exception as error:
            return [], {"broken": [str(error)]}
        if options.pictures:
            item = catalog.items[uid]
            draw_block(item["block_id"], item.get("description", ""), sprites, catalog.palette_rgb, catalog.palette_meta["cc_ramps"]["Red"], options.pictures)
        return sprites, problems

    with ThreadPoolExecutor(8) as pool:
        for uid, (sprites, problems) in zip(uids, pool.map(work, uids)):
            item = catalog.items[uid]
            left = {kind: messages for kind, messages in problems.items() if f"{item['block_id']}:{kind}" not in options.accept}
            failed += bool(left)
            overlap = np.mean([sprite.overlap for sprite in sprites] or [0])
            gap = np.mean([sprite.colour_gap for sprite in sprites if sprite.colour_gap is not None] or [0])
            print(f"{'FAIL' if left else 'pass'}  {item['block_id']}  {item.get('description', '')}  (IoU {overlap:.2f}, colour gap {gap:.0f})")
            for kind, messages in left.items():
                print(f"      {kind}: {'; '.join(messages[:4])}{f'; and {len(messages) - 4} more' if len(messages) > 4 else ''}")
    print(f"{len(uids)} blocks checked, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
