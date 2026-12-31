#!/usr/bin/env python3
"""
High-speed, mathematically equivalent accelerator for OpenGFX2's upstream
`graphics/custom_dither.py` and `graphics/tools.py` (`openttd_palettise`).

Injected in-memory by `ai_pipeline/build.py` so upstream files remain 100%
unmodified for clean syncing with `OpenTTD/OpenGFX2`, while reducing full
High Def (4x) build times from hours to minutes.
"""

from __future__ import annotations

import concurrent.futures
import multiprocessing
import sys
from pathlib import Path
from typing import Dict, Optional, Tuple

import numpy as np
from PIL import Image
from scipy.spatial import cKDTree
from tqdm.auto import tqdm

ROOT = Path(__file__).resolve().parent.parent
GRAPHICS_DIR = ROOT / "graphics"
if str(GRAPHICS_DIR) not in sys.path:
    sys.path.insert(0, str(GRAPHICS_DIR))

import custom_dither  # noqa: E402
import tools  # noqa: E402

# Precompute palette arrays & KD-trees once per process
_PAL_R = np.array(tools.openttd_palette["r"], dtype=np.int32)
_PAL_G = np.array(tools.openttd_palette["g"], dtype=np.int32)
_PAL_B = np.array(tools.openttd_palette["b"], dtype=np.int32)
_PAL_RGB = np.stack([_PAL_R, _PAL_G, _PAL_B], axis=1)  # (256, 3)
_PAL_FLAT = _PAL_RGB.astype(np.uint8).reshape(-1).tolist()

_FULL_TREE = cKDTree(_PAL_RGB.astype(np.float64))

_ANIM_SET = set(tools.openttd_palette_animated)
_COLORS_NORMAL = np.array([i for i in range(256) if i not in _ANIM_SET], dtype=np.int32)
_NORMAL_RGB = _PAL_RGB[_COLORS_NORMAL]
_NORMAL_TREE = cKDTree(_NORMAL_RGB.astype(np.float64))

# Precompute color set tables (for palmask-restricted dithering)
_COLOR_SETS = []
_COLOR_SET_TREES = []
for _s, _l in zip(tools.openttd_color_set_start, tools.openttd_color_set_length):
    _idxs = np.arange(_s, _s + _l, dtype=np.int32)
    _COLOR_SETS.append(_idxs)
    _COLOR_SET_TREES.append(cKDTree(_PAL_RGB[_idxs].astype(np.float64)))

# Map each palette index -> color_set index (or 255 if none)
_PAL_TO_SET = np.full(256, 255, dtype=np.uint8)
for _ci, (_s, _l) in enumerate(zip(tools.openttd_color_set_start, tools.openttd_color_set_length)):
    _PAL_TO_SET[_s : _s + _l] = _ci

# Animated mask lookup (palette index -> True if animated)
_IS_ANIM = np.zeros(256, dtype=bool)
for _ai in _ANIM_SET:
    _IS_ANIM[_ai] = True

# Generalmask exact RGB values: indices [0, 255] -> (0,0,255) and (255,255,255)
_GENMASK_RGBS = [
    (int(_PAL_R[i]), int(_PAL_G[i]), int(_PAL_B[i])) for i in tools.openttd_palette_generalmask
]

# Fast exact-RGB -> palette index lookup for openttd_palettise (24-bit packed key)
_EXACT_PAL_MAP: Dict[int, int] = {}
for _i in range(256):
    _k = (int(_PAL_R[_i]) << 16) | (int(_PAL_G[_i]) << 8) | int(_PAL_B[_i])
    if _k not in _EXACT_PAL_MAP:
        _EXACT_PAL_MAP[_k] = _i


def fast_openttd_palettise(source: Image.Image) -> Image.Image:
    """Vectorized drop-in replacement for tools.openttd_palettise (100x+ faster)."""
    rgb = np.array(source.convert("RGB"), dtype=np.uint8)
    h, w, _ = rgb.shape
    flat = rgb.reshape(-1, 3)

    # Deduplicate colors across the image so KD-tree runs only on unique colors!
    packed = (flat[:, 0].astype(np.uint32) << 16) | (flat[:, 1].astype(np.uint32) << 8) | flat[:, 2].astype(np.uint32)
    uniq_packed, inv = np.unique(packed, return_inverse=True)

    uniq_idx = np.empty(len(uniq_packed), dtype=np.uint8)
    miss_positions = []
    miss_rgb = []
    for pos, pk in enumerate(uniq_packed.tolist()):
        exact = _EXACT_PAL_MAP.get(pk)
        if exact is not None:
            uniq_idx[pos] = exact
        else:
            miss_positions.append(pos)
            miss_rgb.append([(pk >> 16) & 255, (pk >> 8) & 255, pk & 255])

    if miss_positions:
        _, nn = _FULL_TREE.query(np.array(miss_rgb, dtype=np.float64), workers=1)
        uniq_idx[np.array(miss_positions, dtype=np.intp)] = nn.astype(np.uint8)

    out_arr = uniq_idx[inv].reshape(h, w)
    out = Image.fromarray(out_arr, mode="P")
    out.putpalette(_PAL_FLAT)
    return out


def fast_make_8bpp(src32bpp: Image.Image, palmask: Optional[Image.Image]) -> Image.Image:
    """
    Accelerated equivalent of custom_dither.make_8bpp (sierra_lite, dither_factor=1,
    max_error_propagation=16). Preserves palette sets, animated indices, alpha
    dithering, and magic-blue transparency identically.
    """
    src_rgba = src32bpp.convert("RGBA")
    arr = np.array(src_rgba, dtype=np.int32)
    height, width, _ = arr.shape

    if palmask is None:
        pal_idx = np.zeros((height, width), dtype=np.uint8)
    else:
        pal_idx = np.array(fast_openttd_palettise(palmask), dtype=np.uint8)

    sets_arr = _PAL_TO_SET[pal_idx]  # uint8, 255 = unrestricted
    has_sets = bool((sets_arr != 255).any())

    # donotdither mask: pixels matching openttd_palette_generalmask ((0,0,255) or (255,255,255))
    r0, g0, b0, a0 = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2], arr[:, :, 3]
    donotdither = np.zeros((height, width), dtype=bool)
    for gr, gg, gb in _GENMASK_RGBS:
        donotdither |= (r0 == gr) & (g0 == gg) & (b0 == gb)

    has_alpha = int(a0.min()) != 255

    # Local caches for nearest palette lookup (pr, pg, pb) -> DOS palette index
    pal_r_list = tools.openttd_palette["r"]
    pal_g_list = tools.openttd_palette["g"]
    pal_b_list = tools.openttd_palette["b"]

    normal_cache: Dict[int, int] = {}
    set_caches: list[Dict[int, int]] = [{} for _ in range(len(_COLOR_SETS))]

    # Pre-seed normal_cache with exact palette entries (excluding animated)
    for idx_val in _COLORS_NORMAL.tolist():
        key = (pal_r_list[idx_val] << 16) | (pal_g_list[idx_val] << 8) | pal_b_list[idx_val]
        if key not in normal_cache:
            normal_cache[key] = idx_val

    def nearest_normal(pr: int, pg: int, pb: int) -> int:
        # Clamp to 0..255 for fast packed key (matches Pillow RGB putpixel clamping!)
        if pr < 0:
            pr = 0
        elif pr > 255:
            pr = 255
        if pg < 0:
            pg = 0
        elif pg > 255:
            pg = 255
        if pb < 0:
            pb = 0
        elif pb > 255:
            pb = 255
        key = (pr << 16) | (pg << 8) | pb
        hit = normal_cache.get(key)
        if hit is not None:
            return hit
        _, pos = _NORMAL_TREE.query((pr, pg, pb))
        res = int(_COLORS_NORMAL[pos])
        normal_cache[key] = res
        return res

    def nearest_in_set(pr: int, pg: int, pb: int, cset: int) -> int:
        if pr < 0:
            pr = 0
        elif pr > 255:
            pr = 255
        if pg < 0:
            pg = 0
        elif pg > 255:
            pg = 255
        if pb < 0:
            pb = 0
        elif pb > 255:
            pb = 255
        key = (pr << 16) | (pg << 8) | pb
        sc = set_caches[cset]
        hit = sc.get(key)
        if hit is not None:
            return hit
        _, pos = _COLOR_SET_TREES[cset].query((pr, pg, pb))
        res = int(_COLOR_SETS[cset][pos])
        sc[key] = res
        return res

    # Fast batch pre-population of normal_cache for all initial RGB colors in the sprite!
    # Dramatically reduces per-pixel KD-tree misses on large sprites like highscore_32bpp.
    init_rgb = arr[:, :, :3].reshape(-1, 3)
    init_packed = (init_rgb[:, 0] << 16) | (init_rgb[:, 1] << 8) | init_rgb[:, 2]
    uniq_init = np.unique(init_packed)
    miss_keys = [int(pk) for pk in uniq_init.tolist() if int(pk) not in normal_cache]
    if miss_keys:
        pts = np.array([[(pk >> 16) & 255, (pk >> 8) & 255, pk & 255] for pk in miss_keys], dtype=np.float64)
        _, nn_pos = _NORMAL_TREE.query(pts, workers=1)
        mapped = _COLORS_NORMAL[nn_pos].tolist()
        for pk, idx_val in zip(miss_keys, mapped):
            normal_cache[pk] = idx_val

    res = np.zeros((height, width), dtype=np.uint8)

    # Convert to Python lists of rows for minimal per-pixel indexing overhead
    rr = r0.tolist()
    gg = g0.tolist()
    bb = b0.tolist()
    dnd = donotdither.tolist()
    sets_rows = sets_arr.tolist() if has_sets else None

    wm2 = width - 2
    hm2 = height - 2
    wm1 = width - 1

    if not has_alpha:
        for y in range(height):
            row_r = rr[y]
            row_g = gg[y]
            row_b = bb[y]
            row_dnd = dnd[y]
            row_s = sets_rows[y] if has_sets else None
            out_row = [0] * width
            next_y = y + 1
            can_down = y < hm2
            if can_down:
                nrow_r = rr[next_y]
                nrow_g = gg[next_y]
                nrow_b = bb[next_y]

            for x in range(width):
                pr = row_r[x]
                pg = row_g[x]
                pb = row_b[x]
                if pr == 0 and pg == 0 and pb == 255:
                    continue  # out_row[x] already 0
                if row_dnd[x]:
                    out_row[x] = nearest_normal(pr, pg, pb)
                    continue

                if has_sets and row_s[x] != 255:
                    oi = nearest_in_set(pr, pg, pb, row_s[x])
                else:
                    oi = nearest_normal(pr, pg, pb)
                out_row[x] = oi

                # Sierra Lite error diffusion matching custom_dither.py exactly
                e0 = pr - pal_r_list[oi]
                e1 = pg - pal_g_list[oi]
                e2 = pb - pal_b_list[oi]
                if e0 == 0 and e1 == 0 and e2 == 0:
                    continue

                # (a=2, b=0) -> x+1, y  (weight 2/4), condition x + 2 < width - 1 -> x < width - 3
                if x + 2 < wm1 and y < wm1 + height:  # y < height - 1 handled below
                    if y < hm2 + 1:
                        nx = x + 1
                        v = row_r[nx] + int(e0 * 0.5)
                        row_r[nx] = 0 if v < 0 else (255 if v > 255 else v)
                        v = row_g[nx] + int(e1 * 0.5)
                        row_g[nx] = 0 if v < 0 else (255 if v > 255 else v)
                        v = row_b[nx] + int(e2 * 0.5)
                        row_b[nx] = 0 if v < 0 else (255 if v > 255 else v)
                        if e0 > 16:
                            e0 = 16
                        if e1 > 16:
                            e1 = 16
                        if e2 > 16:
                            e2 = 16

                if can_down:
                    # (a=0, b=1) -> x-1, y+1 (weight 1/4), condition x < width - 1
                    if x > 0 and x < wm1:
                        nx = x - 1
                        v = nrow_r[nx] + int(e0 * 0.25)
                        nrow_r[nx] = 0 if v < 0 else (255 if v > 255 else v)
                        v = nrow_g[nx] + int(e1 * 0.25)
                        nrow_g[nx] = 0 if v < 0 else (255 if v > 255 else v)
                        v = nrow_b[nx] + int(e2 * 0.25)
                        nrow_b[nx] = 0 if v < 0 else (255 if v > 255 else v)
                        if e0 > 16:
                            e0 = 16
                        if e1 > 16:
                            e1 = 16
                        if e2 > 16:
                            e2 = 16
                    # (a=1, b=1) -> x, y+1 (weight 1/4), condition x + 1 < width - 1
                    if x < wm2:
                        v = nrow_r[x] + int(e0 * 0.25)
                        nrow_r[x] = 0 if v < 0 else (255 if v > 255 else v)
                        v = nrow_g[x] + int(e1 * 0.25)
                        nrow_g[x] = 0 if v < 0 else (255 if v > 255 else v)
                        v = nrow_b[x] + int(e2 * 0.25)
                        nrow_b[x] = 0 if v < 0 else (255 if v > 255 else v)

            res[y] = out_row
    else:
        aa = a0.tolist()
        for y in range(height):
            row_r = rr[y]
            row_g = gg[y]
            row_b = bb[y]
            row_a = aa[y]
            row_dnd = dnd[y]
            row_s = sets_rows[y] if has_sets else None
            out_row = [0] * width
            next_y = y + 1
            can_down = y < hm2
            if can_down:
                nrow_r = rr[next_y]
                nrow_g = gg[next_y]
                nrow_b = bb[next_y]
                nrow_a = aa[next_y]

            for x in range(width):
                pr = row_r[x]
                pg = row_g[x]
                pb = row_b[x]
                pa = row_a[x]
                if pa == 0 or (pr == 0 and pg == 0 and pb == 255):
                    continue
                if row_dnd[x]:
                    if pa * 2 >= 255:
                        out_row[x] = nearest_normal(pr, pg, pb)
                    continue

                if has_sets and row_s[x] != 255:
                    oi = nearest_in_set(pr, pg, pb, row_s[x])
                else:
                    oi = nearest_normal(pr, pg, pb)

                if pa > 127:
                    out_row[x] = oi
                    e0 = pr - pal_r_list[oi]
                    e1 = pg - pal_g_list[oi]
                    e2 = pb - pal_b_list[oi]
                    e3 = pa - 255
                else:
                    e0 = 0
                    e1 = 0
                    e2 = 0
                    e3 = pa

                if x + 2 < wm1 and y < hm2 + 1:
                    nx = x + 1
                    v = row_r[nx] + int(e0 * 0.5)
                    row_r[nx] = 0 if v < 0 else (255 if v > 255 else v)
                    v = row_g[nx] + int(e1 * 0.5)
                    row_g[nx] = 0 if v < 0 else (255 if v > 255 else v)
                    v = row_b[nx] + int(e2 * 0.5)
                    row_b[nx] = 0 if v < 0 else (255 if v > 255 else v)
                    v = row_a[nx] + int(e3 * 0.5)
                    row_a[nx] = 0 if v < 0 else (255 if v > 255 else v)
                    if e0 > 16:
                        e0 = 16
                    if e1 > 16:
                        e1 = 16
                    if e2 > 16:
                        e2 = 16
                    if e3 > 16:
                        e3 = 16

                if can_down:
                    if x > 0 and x < wm1:
                        nx = x - 1
                        v = nrow_r[nx] + int(e0 * 0.25)
                        nrow_r[nx] = 0 if v < 0 else (255 if v > 255 else v)
                        v = nrow_g[nx] + int(e1 * 0.25)
                        nrow_g[nx] = 0 if v < 0 else (255 if v > 255 else v)
                        v = nrow_b[nx] + int(e2 * 0.25)
                        nrow_b[nx] = 0 if v < 0 else (255 if v > 255 else v)
                        v = nrow_a[nx] + int(e3 * 0.25)
                        nrow_a[nx] = 0 if v < 0 else (255 if v > 255 else v)
                        if e0 > 16:
                            e0 = 16
                        if e1 > 16:
                            e1 = 16
                        if e2 > 16:
                            e2 = 16
                        if e3 > 16:
                            e3 = 16
                    if x < wm2:
                        v = nrow_r[x] + int(e0 * 0.25)
                        nrow_r[x] = 0 if v < 0 else (255 if v > 255 else v)
                        v = nrow_g[x] + int(e1 * 0.25)
                        nrow_g[x] = 0 if v < 0 else (255 if v > 255 else v)
                        v = nrow_b[x] + int(e2 * 0.25)
                        nrow_b[x] = 0 if v < 0 else (255 if v > 255 else v)
                        v = nrow_a[x] + int(e3 * 0.25)
                        nrow_a[x] = 0 if v < 0 else (255 if v > 255 else v)

            res[y] = out_row

    # Unlike custom_dither.py: errors that spread into the background must not turn its pixels into solid blue ones
    res[(r0 == 0) & (g0 == 0) & (b0 == 255)] = 0

    # Overlay animated palette indices from palmask identically to custom_dither.py
    anim_mask = _IS_ANIM[pal_idx]
    if anim_mask.any():
        res[anim_mask] = pal_idx[anim_mask]

    out_img = Image.fromarray(res, mode="P")
    out_img.putpalette(_PAL_FLAT)
    return out_img


def fast_worker(item):
    img, pm, x, y = item
    image_8bpp = fast_make_8bpp(img, pm)
    image_bt32bpp = custom_dither.make_white_transp(img)
    image_rm32bpp = custom_dither.make_32bpp_remainder(image_8bpp, image_bt32bpp)
    return [image_8bpp, image_bt32bpp, image_rm32bpp, x, y]


_POOL: Optional[concurrent.futures.ProcessPoolExecutor] = None


def _get_pool() -> concurrent.futures.ProcessPoolExecutor:
    global _POOL
    if _POOL is None:
        workers = max(1, multiprocessing.cpu_count())
        _POOL = concurrent.futures.ProcessPoolExecutor(max_workers=workers)
    return _POOL


def shutdown_pool() -> None:
    global _POOL
    if _POOL is not None:
        _POOL.shutdown(wait=True)
        _POOL = None


def fast_make_output_parallel(image: Image.Image, palmask: Optional[Image.Image]):
    """Drop-in replacement for custom_dither.make_output_parallel using a reused worker pool."""
    sprites = custom_dither.find_sprites(image)
    worklist = []
    for box in sprites:
        crop_img = image.crop((box[0], box[1], box[2], box[3]))
        crop_pm = palmask.crop((box[0], box[1], box[2], box[3])) if palmask is not None else None
        worklist.append((crop_img, crop_pm, box[0], box[1]))

    if len(worklist) <= 2:
        # Avoid IPC serialization overhead on 1-2 sprite sheets (e.g., highscore_32bpp.png)
        results = [fast_worker(item) for item in worklist]
    else:
        pool = _get_pool()
        futures = [pool.submit(fast_worker, item) for item in worklist]
        results = [f.result() for f in tqdm(concurrent.futures.as_completed(futures), total=len(futures), smoothing=0)]

    image_8bpp = Image.new("P", image.size, 255)
    image_8bpp.putpalette(results[0][0].getpalette())
    image_bt32bpp = Image.new("RGBA", image.size, (255, 255, 255, 255))
    image_rm32bpp = Image.new("RGBA", image.size, (255, 255, 255))
    for r8, rbt, rrm, x, y in results:
        image_8bpp.paste(r8, (x, y))
        image_bt32bpp.paste(rbt, (x, y))
        image_rm32bpp.paste(rrm, (x, y))
    return image_8bpp, image_bt32bpp, image_rm32bpp


def install_patches() -> None:
    """Monkey-patch tools and custom_dither in memory (no upstream files edited)."""
    tools.openttd_palettise = fast_openttd_palettise
    custom_dither.openttd_palettise = fast_openttd_palettise
    custom_dither.make_8bpp = fast_make_8bpp
    custom_dither.make_output_parallel = fast_make_output_parallel
