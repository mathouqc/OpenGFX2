#!/usr/bin/env python3
"""Make the 4x sprites of a batch of vehicles or buildings, from the 1x sheet to the finished 4x sheet.

A batch is a description in ai_pipeline/batches/<batch>.json (sheet, style, subject of every block) and a prompt template
next to it. Working files go to ai_pipeline/tmp/<batch>/. Every command takes block names; without any it does the whole batch.

    python ai_pipeline/batch.py prepare  road_lorries_gen3 spr3532   pose guides and prompts
    python ai_pipeline/batch.py generate road_lorries_gen3 spr3532   have Codex draw them (--tries 3: three drawings to choose from)
    python ai_pipeline/batch.py ingest   road_lorries_gen3 spr3532   put them in the 4x sheet, the other blocks stay as they are
    python ai_pipeline/batch.py wire     road_lorries_gen3 spr3532   add the 4x lines to the .pnml
    python ai_pipeline/batch.py paint    ships spr3677               only correct the colours of finished sprites

"company": false in the batch or in a block keeps blue things blue: water, glass, wrapping paper, whatever never takes the
company colour. "blue_details": true does so for parts that are far from the company colour of the 1x, such as eyes and windows, and
"keep_blue": {"3": [[151, 180]]} for the part at x 151, y 180 of view 3
([x, y, width, height] for a rectangle, where the part touches the paint). "green_rims": 3 takes
leftovers of the green background off, up to 3 pixels from the edges. In `paint` only: "dark_windows": {} makes blue windows dark
where the 1x has windows between white walls, and in the rectangles named like those of "keep_blue"; "gaps": {"4": [[[x, y], ...]]}
makes polygons transparent. "see_through": true makes glass half transparent where the 1x is a chequered mesh of holes, such as an empty tank.
"load_of": "spr3164" says that a block is the loaded version of spr3164. Codex draws it from that one, and `ingest` keeps only the
cargo of the drawing and puts it on the empty vehicle (see cargo.py). Whenever `ingest` or `paint` changes an empty vehicle, all its
loaded versions are put together again. Look at the layer: "not_cargo": {"3": [[x, y, width, height]]} leaves out an edge of the
vehicle that was cut out with the cargo of view 3, and "also_cargo" fills holes where the cargo has the colour of the deck. "heap": true does so for loose cargo (coal, ore, grain). "like" only shows the other block to Codex.
"style" is an approved block of the same sheet, of another batch ("road_lorries_gen3:spr3484"), or the path of a picture.

Then build.py, check_sprites.py, and only then the review.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "graphics"), str(ROOT / "ai_pipeline")]
import custom_dither  # noqa: E402
import tools as graphics_tools  # noqa: E402
from ai_pipeline import cargo, check_frames, fast_dither, ingest_turnaround  # noqa: E402
from ai_pipeline.check_sprites import blue_paint, grown  # noqa: E402

BLUE, GREEN, WHITE = (0, 0, 255), (0, 255, 0), (255, 255, 255)
CELL_WIDTH, CELL_HEIGHT, DIVIDER = 378, 380, 8  # pose guide
MINIMUM_ALPHA = 92
MAXIMUM_STRETCH = 0.1
COMPANY_INDEX = 201  # stands for the whole blue ramp in a palette mask
CODEX_TIMEOUT = 900


class Batch:
    def __init__(self, name: str):
        self.name = name
        self.path = ROOT / "ai_pipeline/batches" / f"{name}.json"
        self.settings = json.loads(self.path.read_text(encoding="utf-8"))
        self.blocks = self.settings["blocks"]
        self.columns, self.rows = self.settings.get("grid", [4, 2])
        self.work = ROOT / "ai_pipeline/tmp" / name
        self.source = ROOT / self.settings["source"]
        self.small_path = ROOT / f"{self.settings['sheet_1x']}_32bpp.png"
        self.large_stem = ROOT / self.settings["sheet_4x"]
        self.small = np.array(Image.open(self.small_path).convert("RGB"))
        texts = [path.read_text(encoding="utf-8") for path in (*(ROOT / "templates").glob("*.pnml"), self.source)]
        self.templates = {
            match[1]: (check_frames.split_arguments(match[2]), match[3])
            for pattern in check_frames.TEMPLATES for text in texts for match in pattern.finditer(text)
        }

    def chosen(self, names: list) -> list:
        unknown = [name for name in names if name not in self.blocks]
        if unknown:
            sys.exit(f"Not in {self.path.name}: {', '.join(unknown)}")
        return names or list(self.blocks)

    def base_line(self, block: str) -> re.Match:
        """The 1x line of a block: (whole line, stem of its sheet, sprites)."""
        found = re.search(rf'^(?:base_graphics|replace) {re.escape(block)}\s*\([^"\n]*"\.\./([^"\n]+)_8bpp\.png"\)\s*\{{([^{{}}]*)\}}[^\n]*$', self.source.read_text(encoding="utf-8"), re.M)
        if not found:
            sys.exit(f"{block}: no base_graphics line in {self.source.name}")
        if found[1] != self.settings["sheet_1x"]:
            sys.exit(f"{block}: its 1x sheet is {found[1]}, not the one of the batch")
        return found

    def boxes(self, block: str) -> list:
        """x, y, width, height of its sprites in the 1x sheet."""
        boxes = list(check_frames.boxes(self.base_line(block)[2], {}, self.templates))
        if len(boxes) != self.columns * self.rows:
            sys.exit(f"{block}: {len(boxes)} sprites, but the grid of the batch holds {self.columns * self.rows}")
        return boxes

    def drawn_from(self, block: str) -> str | None:
        """The empty version of a loaded vehicle."""
        return self.blocks[block].get("load_of") or self.blocks[block].get("like")

    def loads_of(self, blocks: list) -> list:
        """The loaded versions of these blocks that have their cargo already."""
        return [block for block, description in self.blocks.items() if description.get("load_of") in blocks and (cargo.FOLDER / f"{block}.png").is_file()]

    def areas(self, block: str) -> list:
        """Where its sprites are in the 4x sheet."""
        return [(slice(top * 4, (top + height) * 4), slice(left * 4, (left + width) * 4)) for left, top, width, height in self.boxes(block)]

    def takes_company_colour(self, block: str) -> bool:
        return self.blocks[block].get("company", self.settings.get("company", True))

    def enlarged_body(self, block: str) -> str:
        """The sprites of a block for the 4x lines: the same templates, with 4 for the zoom."""
        lines = []
        for name, arguments in check_frames.calls_and_boxes(self.base_line(block)[2]):
            parameters = self.templates[name][0] if name in self.templates else []
            zoom = next((parameters.index(word) for word in ("z", "zoom") if word in parameters), None)
            if zoom is None or zoom >= len(arguments) or arguments[zoom] != "1":
                sys.exit(f"{block}: write its 4x lines by hand, {name or 'a box'} has no zoom to change")
            arguments[zoom] = "4"
            lines.append(f"{name}({', '.join(arguments)})")
        return f" {lines[0]} " if len(lines) == 1 else "\n\t" + "\n\t".join(lines) + "\n"

    def small_cell(self, box: tuple) -> np.ndarray:
        left, top, width, height = box
        return self.small[top:top + height, left:left + width]

    def raw_path(self, block: str) -> Path:
        """The drawing to use: `"drawing": 2` in the description picks the second one of `generate --tries`."""
        number = self.blocks[block].get("drawing")
        return self.work / "raw" / (f"{block}_{number}.png" if number else f"{block}.png")


def without_margin(cell: np.ndarray, background: tuple) -> np.ndarray:
    solid = (cell != background).any(2)
    if not solid.any():
        return cell
    left, top, right, bottom = ingest_turnaround.tight_bbox(solid)
    return cell[top:bottom, left:right]


def on_grid(batch: Batch, cells: list, background: tuple, largest_scale: int = 8) -> Image.Image:
    """Sprites on green, enlarged alike without smoothing, centred between white dividers.

    They fill their cells, whatever room they have in the sheet: a small guide gives a small drawing, blurred in the end.
    """
    cells = [without_margin(cell, background) for cell in cells]
    fitting = 0.94 * min(min(CELL_WIDTH / cell.shape[1], CELL_HEIGHT / cell.shape[0]) for cell in cells)
    scale = min(int(fitting), largest_scale) or fitting  # sprites larger than a cell are reduced
    canvas = Image.new("RGB", (batch.columns * (CELL_WIDTH + DIVIDER) - DIVIDER, batch.rows * (CELL_HEIGHT + DIVIDER) - DIVIDER), WHITE)
    for number, cell in enumerate(cells):
        cell = cell.copy()
        cell[(cell == background).all(2)] = GREEN
        picture = Image.new("RGB", (CELL_WIDTH, CELL_HEIGHT), GREEN)
        large = Image.fromarray(cell).resize((round(cell.shape[1] * scale), round(cell.shape[0] * scale)), Image.Resampling.NEAREST)
        picture.paste(large, ((CELL_WIDTH - large.width) // 2, (CELL_HEIGHT - large.height) // 2))
        canvas.paste(picture, (number % batch.columns * (CELL_WIDTH + DIVIDER), number // batch.columns * (CELL_HEIGHT + DIVIDER)))
    return canvas


def style_picture(batch: Batch, for_block: str) -> Path:
    """An approved block of the family: its first drawing if this computer still has it, or its sprites of the 4x sheet."""
    block = batch.blocks[for_block].get("style") or batch.settings["style"]
    if block.endswith(".png"):
        return ROOT / block
    if ":" in block:
        family, block = block.split(":")
        batch = Batch(family)
        (batch.work / "guides").mkdir(parents=True, exist_ok=True)
    drawing = batch.work / "raw" / f"{block}.png"
    if drawing.is_file():
        return drawing
    sheet = np.array(Image.open(f"{batch.large_stem}_32bpp.png").convert("RGB"))
    cells = [sheet[top * 4:(top + height) * 4, left * 4:(left + width) * 4] for left, top, width, height in batch.boxes(block)]
    path = batch.work / "guides" / f"style_{block}.png"
    on_grid(batch, cells, BLUE, 2).save(path)
    return path


def prepare(batch: Batch, blocks: list) -> None:
    for folder in ("guides", "prompts", "raw"):
        (batch.work / folder).mkdir(parents=True, exist_ok=True)
    template = (batch.path.parent / batch.settings["prompt"]).read_text(encoding="utf-8")
    for block in blocks:
        on_grid(batch, [batch.small_cell(box) for box in batch.boxes(block)], BLUE).save(batch.work / "guides" / f"{block}.png")
        description = batch.blocks[block]
        like = batch.settings["like"] if batch.drawn_from(block) else ""
        text = template.replace("{like}", like)
        for name, words in {**batch.settings.get("defaults", {}), **description}.items():  # {subject} and whatever else the prompt asks for
            text = text.replace(f"{{{name}}}", str(words))
        (batch.work / "prompts" / f"{block}.txt").write_text(text, encoding="utf-8")
    print(f"{len(blocks)} guides and prompts in {batch.work}")


def draw(batch: Batch, block: str, output: Path, style: Path) -> str:
    """Have Codex draw one block; returns what went wrong, or nothing."""
    pictures = [batch.work / "guides" / f"{block}.png", style]
    like = batch.drawn_from(block)
    if like:
        pictures.append(batch.raw_path(like))
    prompt = (batch.work / "prompts" / f"{block}.txt").read_text(encoding="utf-8").replace("{output}", output.as_posix())
    command = [shutil.which("codex") or "codex", "exec", "-s", "workspace-write", "-C", str(ROOT)]
    for picture in pictures:
        command += ["-i", str(picture)]
    try:
        done = subprocess.run([*command, "-"], input=prompt.encode("utf-8"), capture_output=True, timeout=CODEX_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as error:
        return str(error)
    output.with_suffix(".log").write_bytes(done.stdout + done.stderr)
    return "" if output.is_file() else f"no picture, see {output.with_suffix('.log')}"


def generate(batch: Batch, blocks: list, tries: int, jobs: int) -> None:
    prepare(batch, blocks)
    styles = {block: style_picture(batch, block) for block in blocks}
    failed = 0
    # A loaded vehicle is drawn from its empty version, which must exist first.
    for wave in ([block for block in blocks if not batch.drawn_from(block)], [block for block in blocks if batch.drawn_from(block)]):
        tasks = []
        for block in wave:
            like = batch.drawn_from(block)
            if like and not batch.raw_path(like).is_file():
                print(f"{block}: the drawing of {like} is missing")
                failed += 1
                continue
            names = [f"{block}_{number}.png" for number in range(1, tries + 1)] if tries > 1 else [batch.raw_path(block).name]
            tasks += [(block, batch.work / "raw" / name) for name in names]
        for block, output in list(tasks):
            if output.exists():
                print(f"{block}: {output.name} exists already, kept. Move it away to draw it again.")
                tasks.remove((block, output))
        with ThreadPoolExecutor(jobs) as pool:
            for (block, output), problem in zip(tasks, pool.map(lambda task: draw(batch, *task, styles[task[0]]), tasks)):
                failed += bool(problem)
                print(f"{block}: {problem or output.name}", flush=True)
    sys.exit(1 if failed else 0)


def cut_out(drawing: np.ndarray) -> np.ndarray:
    left, top, right, bottom = ingest_turnaround.tight_bbox(drawing[:, :, 3] > 128)
    return drawing[top:bottom, left:right]


def small_outline(small_cell: np.ndarray) -> tuple:
    """Left, top, right and bottom of the 1x sprite in its cell, at the size of the 4x."""
    return tuple(4 * side for side in ingest_turnaround.tight_bbox(~(small_cell == BLUE).all(2)))


def height_correction(vehicle: np.ndarray, small_cell: np.ndarray) -> float:
    """How much to stretch the height, once the width is right, to come closer to the 1x sprite: 10 % at most."""
    left, top, right, bottom = small_outline(small_cell)
    natural_height = vehicle.shape[0] * (right - left) / vehicle.shape[1]
    return min(max((bottom - top) / natural_height, 1 - MAXIMUM_STRETCH), 1 + MAXIMUM_STRETCH)


def place(vehicle: np.ndarray, small_cell: np.ndarray, correction: float, centred: bool) -> np.ndarray:
    """Shrink a drawing to the width of the 1x sprite and set it on the same ground line.

    The width decides because posts, masts and cargo change the height only: fitting both would shrink the whole vehicle.
    """
    cell_height, cell_width = small_cell.shape[0] * 4, small_cell.shape[1] * 4
    left, top, right, bottom = small_outline(small_cell)
    width = right - left
    height = round(vehicle.shape[0] * width / vehicle.shape[1] * correction)
    if height > cell_height:  # nothing may leave the cell; check_sprites.py reports a vehicle that got too small
        width, height = round(width * cell_height / height), cell_height
    shrunk = ingest_turnaround.premultiplied_resize(vehicle, (width, height))
    x = min(max(0, round((left + right - width) / 2)), cell_width - width)
    y = round((top + bottom - height) / 2) if centred else bottom - height
    y = min(max(0, y), cell_height - height)
    colours, solid = shrunk[:, :, :3], shrunk[:, :, 3] >= MINIMUM_ALPHA
    colours[(colours == BLUE).all(2)] = (0, 0, 254)
    colours[(colours == WHITE).all(2)] = (254, 254, 254)
    cell = np.full((cell_height, cell_width, 3), BLUE, np.uint8)
    cell[y:y + height, x:x + width][solid] = colours[solid]
    return cell


def fill_underbody(cell: np.ndarray) -> None:
    """Close the gap between the wheels of a side view, where the 1x is dark and the drawing has none."""
    solid = (cell != BLUE).any(2)
    bottom = np.flatnonzero(solid.any(1)).max() + 1
    wheels = np.flatnonzero(solid[bottom - 2])
    for column in range(wheels.min(), wheels.max() + 1):
        lowest = np.flatnonzero(solid[:, column]).max()
        cell[lowest + 1:bottom - 4, column] = (28, 28, 28)


def soften_blue(cell: np.ndarray) -> None:
    """Keep the paint inside the range of the company colours, so that it recolours evenly."""
    solid = (cell != BLUE).any(2)
    red, green, blue = (cell[:, :, channel].astype(int) for channel in range(3))
    strong = solid & ((blue - green > 85) | (blue - red > 132))
    cell[strong, 1] = np.maximum(green, blue - 85)[strong]
    cell[strong, 0] = np.maximum(red, blue - 132)[strong]
    bright = solid & (cell[:, :, 2] > 232) & (cell[:, :, 0] < 70)
    cell[bright, 2] = 232


def company_mask(cell: np.ndarray, company: bool = True) -> np.ndarray:
    """Palette mask of a cell. Light blue paint, such as a sunlit roof, takes the company colour too."""
    mask = ingest_turnaround.build_1cc_palmask_cell(cell, preserve_colors=True)
    if not company:
        mask[mask == COMPANY_INDEX] = 0
        return mask
    mask[blue_paint(cell)] = COMPANY_INDEX
    return mask


def vehicles_of(batch: Batch, block: str) -> list:
    """The views of a drawing, cut out of their green cells."""
    drawing = np.array(Image.open(batch.raw_path(block)).convert("RGB"))
    columns, rows = ingest_turnaround.find_grid_dividers(drawing, batch.columns, batch.rows)
    green = batch.blocks[block].get("green", False)
    return [
        cut_out(ingest_turnaround.chroma_key_green_and_despill(drawing[top:bottom, left:right], allow_green_subject=green))
        for top, bottom in rows for left, right in columns
    ]


def cells_of(batch: Batch, block: str) -> list:
    """The finished 4x cells of a block, made from its drawing."""
    description = batch.blocks[block]
    vehicles = vehicles_of(batch, block)
    small_cells = [batch.small_cell(box) for box in batch.boxes(block)]
    enlarged = max((right - left) / vehicle.shape[1] for vehicle, (left, _, right, _) in zip(vehicles, map(small_outline, small_cells)))
    if enlarged > 1.05:
        print(f"{block}: a view of the drawing must be enlarged {enlarged:.2f} times, it will be blurred")
    corrections = [height_correction(*pair) for pair in zip(vehicles, small_cells)]
    empty = batch.drawn_from(block)
    if empty and batch.raw_path(empty).is_file():  # loaded and empty: the same cab, so the same correction
        empty_cells = [batch.small_cell(box) for box in batch.boxes(empty)]
        corrections = [height_correction(*pair) for pair in zip(vehicles_of(batch, empty), empty_cells)]
    cells = []
    for number, (vehicle, small_cell, correction) in enumerate(zip(vehicles, small_cells, corrections), 1):
        cell = place(vehicle, small_cell, correction, batch.settings.get("centred", False))
        if number in description.get("fill_underbody", []):
            fill_underbody(cell)
        if batch.takes_company_colour(block):
            soften_blue(cell)
        cells.append(cell)
    return cells


def unpaint(mask: np.ndarray, place: list[int]) -> bool:
    """Take the company colour off the part at [x, y], or off the rectangle [x, y, width, height]. False if there is none."""
    x, y = place[:2]
    painted = mask == COMPANY_INDEX
    chosen = np.zeros_like(painted)
    if len(place) == 4:
        chosen[y:y + place[3], x:x + place[2]] = True
    else:
        parts, _ = ndimage.label(painted, np.ones((3, 3)))
        here = parts[max(0, y - 4):y + 5, max(0, x - 4):x + 5]
        chosen = np.isin(parts, here[here > 0])
    chosen &= painted
    mask[chosen] = 0
    return bool(chosen.any())


def keep_off_company_colour(cell: np.ndarray, mask: np.ndarray) -> None:
    """Free blue pixels, such as eyes, would be dithered to the company colours: bind them to the nearest other colours."""
    red, green, blue = (cell[..., channel].astype(int) for channel in range(3))
    free = (mask == 0) & (blue > red + 10) & (blue >= green) & (cell != BLUE).any(2)
    if not free.any():
        return
    others = [index for index in range(1, 227) if not 198 <= index <= 205 and not 80 <= index <= 87]
    palette = np.array(graphics_tools.openttd_palette_image().getpalette(), int).reshape(-1, 3)[others]
    colours = cell[free].astype(int)
    mask[free] = np.array(others)[((colours[:, None] - palette[None]) ** 2).sum(2).argmin(1)]


def company_area(small_indices: np.ndarray) -> np.ndarray:
    """Where the 1x sprite has the company colour, at the size of the 4x, give or take one pixel of the 1x."""
    return grown(np.kron((small_indices >= 198) & (small_indices <= 205), np.ones((4, 4), bool)), 4)


def window_area(small_indices: np.ndarray) -> np.ndarray:
    """The windows of the 1x sprite, dark pixels between light ones, at the size of the 4x and with some room around them."""
    colours = np.array(graphics_tools.openttd_palette_image().getpalette(), int).reshape(-1, 3)[small_indices]
    company = (small_indices >= 198) & (small_indices <= 205)
    light, dark = (colours.min(2) >= 180) & (small_indices != 255), (colours.max(2) <= 110) & (small_indices != 0) & ~company
    windows = np.zeros_like(dark)
    windows[:, 1:-1] = dark[:, 1:-1] & light[:, :-2] & light[:, 2:]
    large = np.ones((4, 4), bool)
    return grown(np.kron(windows, large), 2) & ~np.kron(company, large)


def darken_windows(cell: np.ndarray, mask: np.ndarray, area: np.ndarray) -> None:
    """Blue glass becomes nearly neutral dark glass, which never takes the company colour."""
    glass = area & (blue_paint(cell) | ((mask >= 198) & (mask <= 205)))
    grey = cell[glass].mean(1)
    cell[glass] = np.clip(grey[:, None] * (0.55, 0.6, 0.75), 0, 254).astype(np.uint8)
    mask[glass] = 0


def open_gap(cell: np.ndarray, mask: np.ndarray, corners: list) -> None:
    """Make a polygon transparent, given by its corners [x, y]."""
    picture = Image.new("1", cell.shape[1::-1])
    ImageDraw.Draw(picture).polygon([tuple(corner) for corner in corners], fill=1)
    gap = np.array(picture)
    cell[gap], mask[gap] = BLUE, 0


def see_through_area(small_indices: np.ndarray) -> np.ndarray:
    """4x area of the chequered holes of the 1x, which stand for glass: empty pixels with a solid one on at least three sides."""
    solid = np.pad(small_indices != 0, 1)
    sides = solid[:-2, 1:-1].astype(int) + solid[2:, 1:-1] + solid[1:-1, :-2] + solid[1:-1, 2:]
    holes = ~solid[1:-1, 1:-1] & (sides >= 3)
    area = np.kron(ndimage.binary_dilation(holes, ndimage.generate_binary_structure(2, 1)), np.ones((4, 4)))
    return ndimage.gaussian_filter(area, 3) > 0.5  # without the stairs of the large pixels


def open_mesh(cell: np.ndarray, mask: np.ndarray, area: np.ndarray) -> None:
    """Make half of the grey glass transparent, as a chequered mesh. The outline, the rings and the shine, which differ from the glass around them, stay whole."""
    colours = cell.astype(int)
    brightness, solid = colours.max(2), (cell != BLUE).any(2)
    around = ndimage.median_filter(brightness, 9)
    glass = area & ndimage.binary_erosion(solid, np.ones((3, 3))) & (brightness - colours.min(2) < 24) & (abs(brightness - around) < 14)
    rows, columns = np.indices(glass.shape)
    holes = glass & ((columns // 2 + rows // 2) % 2 == 0)  # by two pixels: the game would fill a finer mesh when it shrinks the sprite
    cell[holes], mask[holes] = BLUE, 0


def without_green(cell: np.ndarray, mask: np.ndarray, distance: int) -> None:
    """Give greenish pixels, at most this far from the background, the tint and the company colour of the nearest clean ones; their brightness stays."""
    red, green, blue = (cell[..., channel].astype(int) for channel in range(3))
    solid = (cell != BLUE).any(2)
    leftover = ((green > red + 12) & (green >= blue - 25)) | ((green > blue + 15) & (green > red + 5))
    turquoise = (green > red + 25) & (blue > red + 15) & (green >= blue - 15)  # nothing of the 1x has it, wherever it is
    greenish = solid & (turquoise | (leftover & grown(~solid, distance)))
    if not greenish.any() or not (solid & ~greenish).any():
        return
    rows, columns = ndimage.distance_transform_edt(~solid | greenish, return_distances=False, return_indices=True)[:, greenish]
    clean = cell[rows, columns].astype(float)
    brightness = cell[greenish].max(1) / np.maximum(clean.max(1), 1)
    cell[greenish] = np.clip(clean * np.minimum(brightness, 1.3)[:, None], 0, 254).astype(np.uint8)
    mask[greenish] = mask[rows, columns]


def cut_loads(batch: Batch, blocks: list, sheet: np.ndarray, mask: np.ndarray) -> None:
    """Keep the cargo of freshly ingested loaded vehicles as a layer."""
    small_indices = np.array(Image.open(ROOT / f"{batch.settings['sheet_1x']}_8bpp.png"))
    for block in blocks:
        empty = batch.blocks[block]["load_of"]
        views = []
        left_out, added = (batch.blocks[block].get(word, {}) for word in ("not_cargo", "also_cargo"))
        for number, (small_empty, small_loaded, empty_area, area) in enumerate(zip(batch.boxes(empty), batch.boxes(block), batch.areas(empty), batch.areas(block)), 1):
            one, other = (small_indices[top:top + height, left:left + width] for left, top, width, height in (small_empty, small_loaded))
            if one.shape != other.shape:
                sys.exit(f"{block}: its sprites do not have the size of those of {empty}")
            where = np.kron(one != other, np.ones((4, 4), bool))
            views.append((*cargo.cut_cargo(sheet[empty_area], sheet[area], mask[area], where, left_out.get(str(number), []), added.get(str(number), []), batch.blocks[block].get("heap", False)), sheet[empty_area]))
        cargo.save_layer(cargo.FOLDER / f"{block}.png", views)


def put_loads_on(batch: Batch, blocks: list, sheet: np.ndarray, mask: np.ndarray) -> None:
    """Make loaded vehicles from the empty ones and their cargo."""
    for block in blocks:
        empty_areas, areas = batch.areas(batch.blocks[block]["load_of"]), batch.areas(block)
        views = cargo.load_layer(cargo.FOLDER / f"{block}.png", [(width * 4, height * 4) for _, _, width, height in batch.boxes(block)])
        moved = [str(number) for number, (area, view) in enumerate(zip(empty_areas, views), 1) if cargo.moved_away(sheet[area], view)]
        for empty_area, area, view in zip(empty_areas, areas, views):
            sheet[area], mask[area] = cargo.put_on(sheet[empty_area], mask[empty_area], view)
        print(f"{block}: put together from {batch.blocks[block]['load_of']} and its cargo" + (f". LOOK at views {', '.join(moved)}: the vehicle changed next to the cargo" if moved else ""))


def paint(batch: Batch, blocks: list) -> None:
    """Correct finished sprites: the light and dark blue edges of the paint take the company colour; eyes and windows keep theirs."""
    loaded = [block for block in blocks if "load_of" in batch.blocks[block]]
    if loaded:
        sys.exit(f"{', '.join(loaded)}: paint the empty vehicle, its loaded versions follow")
    sheet_path, mask_path = Path(f"{batch.large_stem}_32bpp.png"), Path(f"{batch.large_stem}_palmask.png")
    sheet, mask_picture = np.array(Image.open(sheet_path).convert("RGB")), Image.open(mask_path)
    mask, small_indices = np.array(mask_picture), np.array(Image.open(ROOT / f"{batch.settings['sheet_1x']}_8bpp.png"))
    for block in blocks:
        for number, (left, top, width, height) in enumerate(batch.boxes(block), 1):
            area = slice(top * 4, (top + height) * 4), slice(left * 4, (left + width) * 4)
            for corners in batch.blocks[block].get("gaps", {}).get(str(number), []):
                open_gap(sheet[area], mask[area], corners)
            if batch.blocks[block].get("green_rims"):
                without_green(sheet[area], mask[area], batch.blocks[block]["green_rims"])
            blue, painted = blue_paint(sheet[area]), (mask[area] >= 198) & (mask[area] <= 205)
            near = company_area(small_indices[top:top + height, left:left + width])
            touching = ndimage.binary_propagation(painted, np.ones((3, 3)), mask=painted | blue)
            mask[area][(touching | (blue & near)) & ~painted] = COMPANY_INDEX
            if "dark_windows" in batch.blocks[block]:
                windows = window_area(small_indices[top:top + height, left:left + width])
                for x, y, window_width, window_height in batch.blocks[block]["dark_windows"].get(str(number), []):
                    windows[y:y + window_height, x:x + window_width] = True
                darken_windows(sheet[area], mask[area], windows)
                keep_off_company_colour(sheet[area], mask[area])
    loads = batch.loads_of(blocks)
    put_loads_on(batch, loads, sheet, mask)
    if loads or any(word in batch.blocks[block] for block in blocks for word in ("gaps", "green_rims", "dark_windows")):
        Image.fromarray(sheet).save(sheet_path)
    finished = Image.fromarray(mask)
    finished.putpalette(mask_picture.getpalette())
    finished.save(mask_path)
    convert(sheet_path)
    print(f"{len(blocks)} blocks painted in {mask_path.name}")


def convert(sheet_path: Path) -> None:
    """Make the 8bpp and 32bpp sheets of the game from a source sheet."""
    fast_dither.install_patches()
    try:
        custom_dither.custom_dither_file(str(sheet_path))
    finally:
        fast_dither.shutdown_pool()


def ingest(batch: Batch, blocks: list) -> None:
    missing = [str(batch.raw_path(block)) for block in blocks if not batch.raw_path(block).is_file()]
    if missing:
        sys.exit("No drawing: " + ", ".join(missing))
    with ThreadPoolExecutor(8) as pool:
        finished = dict(zip(blocks, pool.map(lambda block: cells_of(batch, block), blocks)))
    sheet_path, mask_path = Path(f"{batch.large_stem}_32bpp.png"), Path(f"{batch.large_stem}_palmask.png")
    size = (batch.small.shape[0] * 4, batch.small.shape[1] * 4)
    if sheet_path.is_file():
        sheet, mask = np.array(Image.open(sheet_path).convert("RGB")), np.array(Image.open(mask_path))
        if sheet.shape[:2] != size or mask.shape != size:
            sys.exit(f"{sheet_path.name} is not 4 times as large as the 1x sheet")
    else:
        sheet, mask = np.full((*size, 3), 255, np.uint8), np.full(size, 255, np.uint8)
    small_indices = np.array(Image.open(ROOT / f"{batch.settings['sheet_1x']}_8bpp.png"))
    for block, cells in finished.items():
        for number, ((left, top, width, height), cell) in enumerate(zip(batch.boxes(block), cells), 1):
            area = slice(top * 4, (top + height) * 4), slice(left * 4, (left + width) * 4)
            sheet[area] = cell
            mask[area] = company_mask(cell, batch.takes_company_colour(block))
            if batch.blocks[block].get("green_rims"):
                without_green(sheet[area], mask[area], batch.blocks[block]["green_rims"])
            if batch.blocks[block].get("blue_details"):
                near = company_area(small_indices[top:top + height, left:left + width])
                parts, _ = ndimage.label(mask[area] == COMPANY_INDEX, np.ones((3, 3)))
                mask[area][(parts > 0) & ~np.isin(parts, parts[near])] = 0
            for place in batch.blocks[block].get("keep_blue", {}).get(str(number), []):
                if not unpaint(mask[area], place):
                    sys.exit(f"{block}, view {number}: no blue at {place}")
            if batch.takes_company_colour(block):
                keep_off_company_colour(sheet[area], mask[area])
            if batch.blocks[block].get("see_through"):
                open_mesh(sheet[area], mask[area], see_through_area(small_indices[top:top + height, left:left + width]))
    drawn_loads = [block for block in blocks if "load_of" in batch.blocks[block]]
    cut_loads(batch, drawn_loads, sheet, mask)
    put_loads_on(batch, [block for block in batch.blocks if block in drawn_loads or block in batch.loads_of(blocks)], sheet, mask)
    Image.fromarray(sheet).save(sheet_path)
    mask_picture = Image.fromarray(mask)
    mask_picture.putpalette(graphics_tools.openttd_palette_image().getpalette())
    mask_picture.save(mask_path)
    convert(sheet_path)
    print(f"{len(blocks)} blocks written to {sheet_path.relative_to(ROOT).as_posix()}")


def wire(batch: Batch, blocks: list) -> None:
    """Add the 4x lines right after the 1x line, for the blocks that have none."""
    text = batch.source.read_bytes().decode("utf-8")
    large = "../" + batch.settings["sheet_4x"]
    added = 0
    for block in blocks:
        if re.search(rf"^#ez alternative_sprites\s*\({re.escape(block)},", text, re.M):
            print(f"{block}: wired already")
            continue
        line = batch.base_line(block)
        newline = "\r\n" if "\r\n" in text else "\n"
        body = batch.enlarged_body(block)
        lines = (
            line[0].rstrip("\r"),
            f'#ez alternative_sprites({block}, ZOOM_LEVEL_IN_4X, BIT_DEPTH_8BPP, "{large}_8bpp.png") {{{body}}}',
            f'#32 #ez alternative_sprites({block}, ZOOM_LEVEL_IN_4X, BIT_DEPTH_32BPP, "{large}_rm32bpp.png", "{large}_8bpp.png") {{{body}}}',
        )
        before, after = (part.replace("\n", newline) for part in (lines[0], "\n".join(lines)))
        if before not in text:
            sys.exit(f"{block}: mixed line ends in {batch.source.name}")
        text = text.replace(before, after, 1)
        added += 1
    batch.source.write_bytes(text.encode("utf-8"))
    print(f"{added} blocks wired in {batch.source.name}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["prepare", "generate", "ingest", "wire", "paint"])
    parser.add_argument("batch")
    parser.add_argument("blocks", nargs="*")
    parser.add_argument("--tries", type=int, default=1, help="drawings of each block to choose from")
    parser.add_argument("--jobs", type=int, default=3, help="drawings made at the same time")
    options = parser.parse_args()
    batch = Batch(options.batch)
    blocks = batch.chosen(options.blocks)
    if options.command == "generate":
        generate(batch, blocks, options.tries, options.jobs)
    else:
        {"prepare": prepare, "ingest": ingest, "wire": wire, "paint": paint}[options.command](batch, blocks)


if __name__ == "__main__":
    main()
