#!/usr/bin/env python3
"""
AI Sprite Production Pipeline for OpenGFX2 High Def (32bpp 4x zoom).

Compatible with the `image-generator` subagent workflow:
  1. `extract`  : Split a 1x source spritesheet into individual sprite cells,
                  create 4x nearest-neighbor silhouette references and padded
                  visual guides, detect 1CC/2CC/animated OpenTTD palette usage,
                  and emit `manifest.json` with tailored generation prompts.
  2. `ingest`   : Take raw AI-generated image(s) from `image-generator`, remove
                  uniform/chroma background cleanly (no blue halo), align and
                  scale strictly to the 4x reference bounding box, optionally
                  match OpenGFX2 color harmony, and write magic-blue 4x cells.
  3. `compose`  : Reassemble all 4x sprite cells into a valid OpenGFX2 4x
                  spritesheet (`*_32bpp.png` + optional `*_palmask.png`) with
                  exact 4x dimensions and pure-white (255,255,255) gutters so
                  upstream `graphics/custom_dither.py` processes it natively.
  4. `validate` : Run automated QA checks (4x dimensions, find_sprites box
                  count, silhouette IoU vs 1x ref, fringe/halo checks, 1CC/2CC
                  mask checks) and generate a side-by-side comparison sheet.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
GRAPHICS_DIR = ROOT / "graphics"
if str(GRAPHICS_DIR) not in sys.path:
    sys.path.insert(0, str(GRAPHICS_DIR))

from custom_dither import find_sprites  # noqa: E402
from tools import openttd_palette, openttd_palette_animated, openttd_palettise  # noqa: E402

# OpenTTD DOS palette special index ranges
IDX_1CC = set(range(198, 206))  # Primary company colour (dark blue ramp)
IDX_2CC = set(range(80, 88))    # Secondary company colour (green ramp)
IDX_ANIM = set(openttd_palette_animated)

# Build fast RGB lookup table for DOS palette
PAL_RGB = np.stack(
    [
        np.array(openttd_palette["r"], dtype=np.uint8),
        np.array(openttd_palette["g"], dtype=np.uint8),
        np.array(openttd_palette["b"], dtype=np.uint8),
    ],
    axis=1,
)

CATEGORY_STYLE_GUIDANCE: Dict[str, str] = {
    "vehicles": (
        "OpenTTD isometric vehicle sprite, crisp miniature pixel-art-inspired 32-bit illustration, "
        "clean mechanical edges, exact dimetric 2:1 orientation matching the reference, "
        "sunlight from upper-right, solid flat magenta (#FF00FF) studio background with no ground shadow, "
        "no text, no border, no motion blur."
    ),
    "towns": (
        "OpenTTD isometric building sprite, dimetric 2:1 projection matching the exact footprint and roof geometry "
        "of the reference, crisp architectural details (windows, roof tiles, brickwork), sunlight from upper-right "
        "(brighter right/SE wall, shaded left/SW wall), miniature stylized game art (not photorealistic), "
        "solid flat magenta (#FF00FF) background with no cast shadow outside the footprint."
    ),
    "industries": (
        "OpenTTD isometric industrial structure sprite, dimetric 2:1 projection strictly matching the reference "
        "silhouette and base footprint, crisp stylized industrial details (pipes, roofs, silos, machinery), "
        "sunlight from upper-right, solid flat magenta (#FF00FF) background."
    ),
    "stations": (
        "OpenTTD isometric transport station/depot/dock sprite, dimetric 2:1 projection matching exact track/road "
        "alignment of the reference, clean stylized game art, sunlight from upper-right, solid flat magenta (#FF00FF) background."
    ),
    "signals": (
        "OpenTTD isometric railway signal sprite, ultra-crisp readable silhouette at small scale, "
        "high contrast signal lamps/arms matching the reference state, solid flat magenta (#FF00FF) background."
    ),
    "trees": (
        "OpenTTD isometric tree sprite, stylized miniature foliage clusters (not photorealistic noise), "
        "sunlight from upper-right, solid flat magenta (#FF00FF) background with crisp edges."
    ),
    "effects": (
        "OpenTTD stylized game effect sprite (smoke/explosion/radar), clean readable silhouette matching the "
        "reference animation frame, solid flat magenta (#FF00FF) background."
    ),
    "icons": (
        "OpenTTD crisp 2D GUI icon / manager face portrait, clean pixel-art-inspired high-resolution 32-bit "
        "illustration strictly matching the reference composition and colors, solid flat magenta (#FF00FF) background."
    ),
    "default": (
        "OpenTTD OpenGFX2 High Def 4x sprite, crisp stylized miniature 32-bit game art, dimetric 2:1 projection, "
        "sunlight from upper-right, strictly matching the reference shape, orientation, and color scheme, "
        "solid flat magenta (#FF00FF) background."
    ),
}


def detect_palette_flags(cell_rgba: Image.Image, palmask_cell: Optional[Image.Image] = None) -> dict:
    """Detect whether a 1x sprite uses 1CC, 2CC, or animated DOS palette indices."""
    check_img = palmask_cell if palmask_cell is not None else cell_rgba
    arr = np.array(check_img.convert("RGBA"))
    rgb = arr[:, :, :3]
    alpha = arr[:, :, 3]
    fg = (alpha > 0) & ~((rgb[:, :, 0] == 0) & (rgb[:, :, 1] == 0) & (rgb[:, :, 2] == 255))
    fg_count = int(fg.sum())
    if fg_count == 0:
        return {
            "foreground_pixels_1x": 0,
            "has_1cc": False,
            "has_2cc": False,
            "has_animated": False,
            "recommended_32bpp_mode": "bt32bpp",
        }

    # Exact match against DOS palette for speed & accuracy
    pal_img = openttd_palettise(check_img.convert("RGB"))
    idx = np.array(pal_img)
    fg_idx = set(int(v) for v in np.unique(idx[fg]))

    has_1cc = bool(fg_idx & IDX_1CC)
    has_2cc = bool(fg_idx & IDX_2CC)
    has_anim = bool(fg_idx & IDX_ANIM)
    needs_rm = has_1cc or has_2cc or has_anim or (palmask_cell is not None)

    return {
        "foreground_pixels_1x": fg_count,
        "has_1cc": has_1cc,
        "has_2cc": has_2cc,
        "has_animated": has_anim,
        "recommended_32bpp_mode": "rm32bpp" if needs_rm else "bt32bpp",
    }


def make_foreground_mask_from_cell(cell: Image.Image) -> np.ndarray:
    """Return boolean mask of non-background pixels inside a sprite cell."""
    arr = np.array(cell.convert("RGBA"))
    r, g, b, a = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2], arr[:, :, 3]
    is_magic_blue = (r == 0) & (g == 0) & (b == 255)
    is_pure_white = (r == 255) & (g == 255) & (b == 255)
    return (a > 127) & ~is_magic_blue & ~is_pure_white


def make_ai_guide_image(cell_1x: Image.Image, target_canvas: int = 512) -> Image.Image:
    """
    Create a clean high-resolution visual reference image for `image-generator`:
    replaces magic blue with flat magenta (#FF00FF), scales up cleanly by an
    integer factor with generous padding so the model sees clear silhouette & colors.
    """
    arr = np.array(cell_1x.convert("RGBA"))
    r, g, b, a = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2], arr[:, :, 3]
    bg = (a < 128) | ((r == 0) & (g == 0) & (b == 255))
    arr[bg] = [255, 0, 255, 255]
    clean = Image.fromarray(arr[:, :, :3], mode="RGB")

    w, h = clean.size
    inner_max = int(target_canvas * 0.78)
    scale = max(1, min(inner_max // max(w, 1), inner_max // max(h, 1)))
    scaled = clean.resize((w * scale, h * scale), Image.Resampling.NEAREST)

    canvas = Image.new("RGB", (target_canvas, target_canvas), (255, 0, 255))
    ox = (target_canvas - scaled.width) // 2
    oy = (target_canvas - scaled.height) // 2
    canvas.paste(scaled, (ox, oy))
    return canvas


def guess_category(sheet_path: Path) -> str:
    parts = [p.lower() for p in sheet_path.parts]
    for key in CATEGORY_STYLE_GUIDANCE:
        if key in parts:
            return key
    return "default"


def cmd_extract(args: argparse.Namespace) -> None:
    sheet_path = Path(args.sheet).resolve()
    if not sheet_path.is_file():
        raise FileNotFoundError(f"Sprite sheet not found: {sheet_path}")

    out_dir = Path(args.workdir).resolve()
    refs_dir = out_dir / "refs_4x"
    guides_dir = out_dir / "guides"
    cells_1x_dir = out_dir / "cells_1x"
    raw_ai_dir = out_dir / "raw_ai"
    ingested_dir = out_dir / "ingested_4x"
    for d in (refs_dir, guides_dir, cells_1x_dir, raw_ai_dir, ingested_dir):
        d.mkdir(parents=True, exist_ok=True)

    palmask_path = Path(str(sheet_path).replace("_32bpp.png", "_palmask.png"))
    palmask_img = Image.open(palmask_path) if palmask_path.is_file() and palmask_path != sheet_path else None

    sheet_img = Image.open(sheet_path)
    boxes = find_sprites(sheet_img)
    # Sort deterministically top-to-bottom, left-to-right
    boxes.sort(key=lambda b: (b[1], b[0]))

    cat = args.category or guess_category(sheet_path)
    style_prompt = CATEGORY_STYLE_GUIDANCE.get(cat, CATEGORY_STYLE_GUIDANCE["default"])

    rel_sheet = sheet_path.relative_to(ROOT).as_posix() if sheet_path.is_relative_to(ROOT) else str(sheet_path)

    # Automatically pull PNML sprite block descriptions (inline + section comments) for richer AI prompts
    pnml_entries = []
    try:
        from ai_pipeline.pnml_descriptions import lookup_sheet_sprite_descriptions, match_box_to_pnml
        pnml_entries = lookup_sheet_sprite_descriptions(rel_sheet)
    except Exception:
        match_box_to_pnml = None  # type: ignore

    sprites_meta = []
    any_rm = False
    seen_blocks = {}
    for idx, (x0, y0, x1, y1) in enumerate(boxes):
        w, h = x1 - x0, y1 - y0
        cell_1x = sheet_img.crop((x0, y0, x1, y1))
        pm_1x = palmask_img.crop((x0, y0, x1, y1)) if palmask_img is not None else None

        flags = detect_palette_flags(cell_1x, pm_1x)
        if flags["recommended_32bpp_mode"] == "rm32bpp":
            any_rm = True

        cell_1x_name = f"sprite_{idx:03d}.png"
        cell_1x.save(cells_1x_dir / cell_1x_name)

        ref_4x = cell_1x.resize((w * 4, h * 4), Image.Resampling.NEAREST)
        ref_4x.save(refs_dir / cell_1x_name)

        guide = make_ai_guide_image(cell_1x, target_canvas=args.guide_size)
        guide.save(guides_dir / cell_1x_name)

        if pm_1x is not None:
            pm_4x = pm_1x.resize((w * 4, h * 4), Image.Resampling.NEAREST)
            pm_4x.save(refs_dir / f"sprite_{idx:03d}_palmask.png")

        cc_note = ""
        if flags["has_1cc"]:
            cc_note += " Keep primary company-colored regions in saturated dark blue matching the reference."
        if flags["has_2cc"]:
            cc_note += " Keep secondary company-colored regions in green matching the reference."

        pnml_hit = match_box_to_pnml((int(x0), int(y0), int(x1), int(y1)), pnml_entries) if pnml_entries and match_box_to_pnml else None
        block_id = pnml_hit["block_id"] if pnml_hit else ""
        pnml_desc = pnml_hit["description"] if pnml_hit else ""
        view_idx = pnml_hit["view_idx"] if pnml_hit else None
        if block_id and block_id not in seen_blocks:
            seen_blocks[block_id] = pnml_desc

        subj_note = f"Subject: {pnml_desc}. " if pnml_desc else ""
        prompt = (
            f"Redraw and upscale this OpenTTD OpenGFX2 sprite to crisp 4x high-definition 32-bit detail. "
            f"{subj_note}{style_prompt}{cc_note} Use natural self-colored shaded edges matching official "
            f"OpenGFX2 4x sprites (NO uniform black ink comic outlines). Preserve exact silhouette, "
            f"viewing angle, proportions, and colors from the reference image."
        )

        sprites_meta.append(
            {
                "index": idx,
                "filename": cell_1x_name,
                "block_id": block_id,
                "pnml_description": pnml_desc,
                "view_idx": view_idx,
                "bbox_1x": [int(x0), int(y0), int(x1), int(y1)],
                "size_1x": [int(w), int(h)],
                "bbox_4x": [int(x0 * 4), int(y0 * 4), int(x1 * 4), int(y1 * 4)],
                "size_4x": [int(w * 4), int(h * 4)],
                "palette": flags,
                "prompt": prompt,
                "raw_ai_expected": str((raw_ai_dir / cell_1x_name).relative_to(out_dir).as_posix()),
            }
        )

    suggested_4x = rel_sheet.replace("/64/", "/256/").replace("/1/", "/4/")
    manifest = {
        "source_sheet_1x": rel_sheet,
        "suggested_target_4x": suggested_4x,
        "has_source_palmask": palmask_img is not None,
        "recommended_sheet_mode": "rm32bpp" if any_rm else "bt32bpp",
        "category": cat,
        "pnml_blocks": seen_blocks,
        "sheet_size_1x": list(sheet_img.size),
        "sheet_size_4x": [sheet_img.width * 4, sheet_img.height * 4],
        "sprite_count": len(sprites_meta),
        "sprites": sprites_meta,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[extract] Extracted {len(sprites_meta)} sprites from {rel_sheet} ({len(seen_blocks)} PNML blocks described)")
    print(f"[extract] Sheet 1x={sheet_img.size} -> Target 4x={manifest['sheet_size_4x']} | Mode={manifest['recommended_sheet_mode']}")
    print(f"[extract] Manifest written to {out_dir / 'manifest.json'}")
    print(f"[extract] Place generated images in {raw_ai_dir} (matching sprite_NNN.png) then run `ingest`.")


def remove_background_smart(img: Image.Image, chroma_tol: float = 48.0) -> Image.Image:
    """
    Extract foreground RGBA from a raw AI output image:
    - If image already has meaningful transparency, preserve it and clean low-alpha fringe.
    - Otherwise sample corner pixels (typically flat magenta #FF00FF or uniform studio bg)
      and perform flood-fill + color-distance keying with edge de-spill.
    """
    rgba = img.convert("RGBA")
    arr = np.array(rgba, dtype=np.float32)
    h, w, _ = arr.shape

    alpha = arr[:, :, 3]
    if alpha.min() < 240:
        # Clean semi-transparent halo pixels
        out = arr.copy()
        out[alpha < 128, 3] = 0
        out[alpha >= 128, 3] = 255
        return Image.fromarray(out.astype(np.uint8), mode="RGBA")

    rgb = arr[:, :, :3]
    # Sample 4 corners (8x8 patches) to estimate background color
    pad = max(2, min(8, h // 16, w // 16))
    corners = np.concatenate(
        [
            rgb[:pad, :pad].reshape(-1, 3),
            rgb[:pad, -pad:].reshape(-1, 3),
            rgb[-pad:, :pad].reshape(-1, 3),
            rgb[-pad:, -pad:].reshape(-1, 3),
        ],
        axis=0,
    )
    bg_color = np.median(corners, axis=0)

    # Euclidean distance in RGB space to detected background color
    dist = np.linalg.norm(rgb - bg_color[None, None, :], axis=2)

    # Flood-fill from image border through pixels within tolerance (avoids punching holes inside sprite)
    candidate_bg = dist <= chroma_tol
    visited = np.zeros((h, w), dtype=bool)
    stack: List[Tuple[int, int]] = []
    for x in range(w):
        if candidate_bg[0, x]:
            stack.append((0, x))
        if candidate_bg[h - 1, x]:
            stack.append((h - 1, x))
    for y in range(h):
        if candidate_bg[y, 0]:
            stack.append((y, 0))
        if candidate_bg[y, w - 1]:
            stack.append((y, w - 1))

    while stack:
        cy, cx = stack.pop()
        if visited[cy, cx]:
            continue
        visited[cy, cx] = True
        for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
            if 0 <= ny < h and 0 <= nx < w and not visited[ny, nx] and candidate_bg[ny, nx]:
                stack.append((ny, nx))

    out = arr.copy()
    out[visited, 3] = 0

    # Strip 1-2px magenta/bg spill fringe directly adjacent to background
    bg_is_magenta = (bg_color[0] > 180) and (bg_color[1] < 80) and (bg_color[2] > 180)
    if bg_is_magenta:
        # Remove border pixels that are strongly magenta-tinted
        magenta_score = (rgb[:, :, 0] + rgb[:, :, 2]) * 0.5 - rgb[:, :, 1]
        dilated_bg = visited.copy()
        dilated_bg[1:, :] |= visited[:-1, :]
        dilated_bg[:-1, :] |= visited[1:, :]
        dilated_bg[:, 1:] |= visited[:, :-1]
        dilated_bg[:, :-1] |= visited[:, 1:]
        fringe = dilated_bg & (~visited) & (magenta_score > 75)
        out[fringe, 3] = 0

    return Image.fromarray(out.astype(np.uint8), mode="RGBA")


def fit_to_reference_bbox(
    fg_rgba: Image.Image,
    ref_4x: Image.Image,
    align_mode: str = "bottom",
    color_match: float = 0.2,
    use_alpha_output: bool = False,
) -> Image.Image:
    """
    Crop foreground of `fg_rgba`, scale proportionally to match the foreground
    bounding box of `ref_4x`, align cleanly (bottom-center for buildings/trees,
    center for vehicles/icons), optionally nudge RGB mean/std toward `ref_4x`,
    and place on magic-blue (0,0,255) background.
    """
    ref_mask = make_foreground_mask_from_cell(ref_4x)
    target_w, target_h = ref_4x.size

    fg_arr = np.array(fg_rgba.convert("RGBA"))
    fg_alpha = fg_arr[:, :, 3] > 127
    ys, xs = np.where(fg_alpha)
    if len(xs) == 0:
        raise ValueError("No foreground pixels remained after background removal.")
    crop_fg = fg_rgba.crop((int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1))

    rys, rxs = np.where(ref_mask)
    if len(rxs) == 0:
        rx0, ry0, rx1, ry1 = 0, 0, target_w, target_h
    else:
        rx0, ry0, rx1, ry1 = int(rxs.min()), int(rys.min()), int(rxs.max()) + 1, int(rys.max()) + 1
    rw, rh = max(1, rx1 - rx0), max(1, ry1 - ry0)

    scale = min(rw / crop_fg.width, rh / crop_fg.height)
    new_w = max(1, int(round(crop_fg.width * scale)))
    new_h = max(1, int(round(crop_fg.height * scale)))

    # Resize RGB with LANCZOS and alpha with BILINEAR -> hard threshold (prevents colored halos)
    rgb_resized = crop_fg.convert("RGB").resize((new_w, new_h), Image.Resampling.LANCZOS)
    a_resized = crop_fg.split()[3].resize((new_w, new_h), Image.Resampling.BILINEAR)
    a_hard = np.where(np.array(a_resized) >= 128, 255, 0).astype(np.uint8)

    # Gentle color harmony anchoring against 1x reference
    rgb_np = np.array(rgb_resized, dtype=np.float32)
    if color_match > 0 and len(rxs) > 0:
        ref_rgb = np.array(ref_4x.convert("RGB"), dtype=np.float32)
        ref_fg_px = ref_rgb[ref_mask]
        cur_fg_mask = a_hard > 127
        if cur_fg_mask.sum() > 0:
            cur_fg_px = rgb_np[cur_fg_mask]
            ref_mean = ref_fg_px.mean(axis=0)
            cur_mean = cur_fg_px.mean(axis=0)
            shift = (ref_mean - cur_mean) * color_match
            rgb_np[cur_fg_mask] = np.clip(rgb_np[cur_fg_mask] + shift, 0, 255)

    # Avoid accidentally producing pure magic blue (0,0,255) or pure white (255,255,255) inside foreground
    fg_px_mask = a_hard > 127
    rgb_u8 = rgb_np.astype(np.uint8)
    bad_blue = fg_px_mask & (rgb_u8[:, :, 0] == 0) & (rgb_u8[:, :, 1] == 0) & (rgb_u8[:, :, 2] == 255)
    rgb_u8[bad_blue, 2] = 254
    bad_white = fg_px_mask & (rgb_u8[:, :, 0] == 255) & (rgb_u8[:, :, 1] == 255) & (rgb_u8[:, :, 2] == 255)
    rgb_u8[bad_white] = [254, 254, 254]

    placed_rgba = Image.fromarray(np.dstack([rgb_u8, a_hard]), mode="RGBA")

    # Compute placement coordinates inside (target_w, target_h)
    ox = rx0 + (rw - new_w) // 2
    if align_mode == "bottom":
        oy = ry1 - new_h
    else:
        oy = ry0 + (rh - new_h) // 2

    if use_alpha_output:
        canvas = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
        canvas.paste(placed_rgba, (ox, oy), placed_rgba)
        return canvas

    canvas = Image.new("RGB", (target_w, target_h), (0, 0, 255))
    canvas.paste(placed_rgba.convert("RGB"), (ox, oy), placed_rgba.split()[3])
    return canvas


def cmd_ingest(args: argparse.Namespace) -> None:
    workdir = Path(args.workdir).resolve()
    manifest = json.loads((workdir / "manifest.json").read_text(encoding="utf-8"))
    raw_dir = workdir / "raw_ai"
    refs_dir = workdir / "refs_4x"
    out_dir = workdir / "ingested_4x"
    out_dir.mkdir(parents=True, exist_ok=True)

    align_mode = args.align
    if align_mode == "auto":
        align_mode = "bottom" if manifest["category"] in ("towns", "industries", "stations", "trees", "signals") else "center"

    processed = 0
    skipped = 0
    for sp in manifest["sprites"]:
        fname = sp["filename"]
        raw_path = raw_dir / fname
        if not raw_path.is_file():
            # Also check jpg/webp variants
            found = None
            for ext in (".jpg", ".jpeg", ".webp"):
                cand = raw_path.with_suffix(ext)
                if cand.is_file():
                    found = cand
                    break
            if found is None:
                skipped += 1
                continue
            raw_path = found

        ref_4x = Image.open(refs_dir / fname)
        raw_img = Image.open(raw_path)
        fg_rgba = remove_background_smart(raw_img, chroma_tol=args.chroma_tol)
        cell_4x = fit_to_reference_bbox(
            fg_rgba,
            ref_4x,
            align_mode=align_mode,
            color_match=args.color_match,
            use_alpha_output=args.alpha,
        )
        cell_4x.save(out_dir / fname)
        processed += 1

    print(f"[ingest] Processed {processed} sprites ({skipped} missing in {raw_dir}) -> {out_dir}")


def cmd_compose(args: argparse.Namespace) -> None:
    workdir = Path(args.workdir).resolve()
    manifest = json.loads((workdir / "manifest.json").read_text(encoding="utf-8"))
    ingested_dir = workdir / "ingested_4x"
    refs_dir = workdir / "refs_4x"

    w4, h4 = manifest["sheet_size_4x"]
    sheet_mode = "RGBA" if args.alpha else "RGB"
    bg_fill = (255, 255, 255, 255) if args.alpha else (255, 255, 255)
    out_sheet = Image.new(sheet_mode, (w4, h4), bg_fill)

    pm_sheet = None
    if manifest.get("has_source_palmask"):
        src_pm = ROOT / manifest["source_sheet_1x"].replace("_32bpp.png", "_palmask.png")
        if src_pm.is_file():
            pm_sheet = Image.open(src_pm).resize((w4, h4), Image.Resampling.NEAREST)

    used_ai = 0
    used_fallback = 0
    for sp in manifest["sprites"]:
        fname = sp["filename"]
        x0, y0, x1, y1 = sp["bbox_4x"]
        cell_path = ingested_dir / fname
        if cell_path.is_file():
            cell = Image.open(cell_path).convert(sheet_mode)
            used_ai += 1
        elif args.fallback_ref:
            cell = Image.open(refs_dir / fname).convert(sheet_mode)
            used_fallback += 1
        else:
            raise FileNotFoundError(
                f"Missing ingested 4x sprite {cell_path}. Run `ingest` first or pass --fallback-ref for partial preview."
            )
        if cell.size != (x1 - x0, y1 - y0):
            raise ValueError(f"Size mismatch for {fname}: got {cell.size}, expected {(x1 - x0, y1 - y0)}")
        out_sheet.paste(cell, (x0, y0))

    out_path = Path(args.output).resolve() if args.output else (workdir / "composed_4x_32bpp.png")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_sheet.save(out_path, "PNG")
    print(f"[compose] Saved {out_path} ({w4}x{h4}) | AI cells={used_ai}, fallback={used_fallback}")

    if pm_sheet is not None:
        pm_out = Path(str(out_path).replace("_32bpp.png", "_palmask.png"))
        if pm_out != out_path:
            pm_sheet.save(pm_out, "PNG")
            print(f"[compose] Saved 4x palmask {pm_out}")


def cmd_validate(args: argparse.Namespace) -> None:
    workdir = Path(args.workdir).resolve()
    manifest = json.loads((workdir / "manifest.json").read_text(encoding="utf-8"))
    sheet_path = Path(args.sheet).resolve() if args.sheet else (workdir / "composed_4x_32bpp.png")
    if not sheet_path.is_file():
        raise FileNotFoundError(f"Composed 4x sheet not found: {sheet_path}")

    img_4x = Image.open(sheet_path)
    expected_size = tuple(manifest["sheet_size_4x"])
    errors: List[str] = []
    warnings: List[str] = []

    if img_4x.size != expected_size:
        errors.append(f"Dimensions mismatch: got {img_4x.size}, expected {expected_size}")

    boxes_4x = find_sprites(img_4x)
    if len(boxes_4x) != manifest["sprite_count"]:
        warnings.append(
            f"find_sprites() detected {len(boxes_4x)} boxes vs {manifest['sprite_count']} in 1x sheet "
            "(check white (255,255,255) borders and interior pure-white pixels)."
        )

    ious: List[float] = []
    halo_warnings = 0
    refs_dir = workdir / "refs_4x"
    preview_rows: List[Image.Image] = []

    for sp in manifest["sprites"]:
        x0, y0, x1, y1 = sp["bbox_4x"]
        cell_4x = img_4x.crop((x0, y0, x1, y1))
        ref_4x = Image.open(refs_dir / sp["filename"])

        m_new = make_foreground_mask_from_cell(cell_4x)
        m_ref = make_foreground_mask_from_cell(ref_4x)
        inter = int((m_new & m_ref).sum())
        union = int((m_new | m_ref).sum())
        iou = (inter / union) if union > 0 else 1.0
        ious.append(iou)
        if iou < 0.55:
            warnings.append(f"{sp['filename']}: low silhouette IoU={iou:.2f} (check alignment/scale)")

        # Check for magic-blue fringe (pixels near pure blue 0,0,255 inside foreground)
        arr = np.array(cell_4x.convert("RGB"))
        near_blue = m_new & (arr[:, :, 0] < 25) & (arr[:, :, 1] < 25) & (arr[:, :, 2] > 215)
        if int(near_blue.sum()) > max(8, int(m_new.sum() * 0.02)):
            halo_warnings += 1

        if len(preview_rows) < 24:
            cw, ch = ref_4x.size
            pair = Image.new("RGB", (cw * 2 + 12, ch + 8), (40, 40, 40))
            pair.paste(ref_4x.convert("RGB"), (4, 4))
            pair.paste(cell_4x.convert("RGB"), (cw + 8, 4))
            preview_rows.append(pair)

    if halo_warnings:
        warnings.append(f"{halo_warnings} sprite(s) show potential near-blue (#0000FF) fringe pixels.")

    # Save visual QA comparison sheet
    if preview_rows:
        max_w = max(r.width for r in preview_rows)
        tot_h = sum(r.height for r in preview_rows)
        contact = Image.new("RGB", (max_w, tot_h), (30, 30, 30))
        cy = 0
        for r in preview_rows:
            contact.paste(r, (0, cy))
            cy += r.height
        contact.save(workdir / "preview_compare.png")

    mean_iou = float(np.mean(ious)) if ious else 0.0
    min_iou = float(np.min(ious)) if ious else 0.0
    report = {
        "sheet": str(sheet_path),
        "dimensions_ok": img_4x.size == expected_size,
        "box_count_1x": manifest["sprite_count"],
        "box_count_4x": len(boxes_4x),
        "mean_silhouette_iou": round(mean_iou, 4),
        "min_silhouette_iou": round(min_iou, 4),
        "errors": errors,
        "warnings": warnings,
        "passed": len(errors) == 0,
    }
    (workdir / "validation_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(f"[validate] Dimensions OK={report['dimensions_ok']} | Boxes={len(boxes_4x)}/{manifest['sprite_count']}")
    print(f"[validate] Silhouette IoU: mean={mean_iou:.3f}, min={min_iou:.3f}")
    print(f"[validate] Errors={len(errors)}, Warnings={len(warnings)} | Passed={report['passed']}")
    for e in errors:
        print(f"  ERROR: {e}")
    for w in warnings[:10]:
        print(f"  WARN:  {w}")
    if preview_rows:
        print(f"[validate] Visual comparison saved to {workdir / 'preview_compare.png'}")
    if errors:
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="OpenGFX2 AI 4x Sprite Production Pipeline")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ext = sub.add_parser("extract", help="Extract 1x spritesheet into 4x refs, guides, and manifest.json")
    p_ext.add_argument("sheet", help="Path to 1x *_32bpp.png sprite sheet")
    p_ext.add_argument("--workdir", required=True, help="Working directory (e.g. ai_pipeline/tmp/road_buses)")
    p_ext.add_argument("--category", default=None, help="Override style category")
    p_ext.add_argument("--guide-size", type=int, default=512, help="Square canvas size for AI guide images")
    p_ext.set_defaults(func=cmd_extract)

    p_ing = sub.add_parser("ingest", help="Post-process raw AI images into aligned 4x magic-blue sprite cells")
    p_ing.add_argument("--workdir", required=True, help="Working directory created by `extract`")
    p_ing.add_argument("--align", choices=["auto", "bottom", "center"], default="auto")
    p_ing.add_argument("--chroma-tol", type=float, default=48.0, help="RGB distance tolerance for background removal")
    p_ing.add_argument("--color-match", type=float, default=0.2, help="0..1 gentle mean RGB anchor toward 1x ref")
    p_ing.add_argument("--alpha", action="store_true", help="Output RGBA alpha cells instead of magic-blue RGB")
    p_ing.set_defaults(func=cmd_ingest)

    p_cmp = sub.add_parser("compose", help="Assemble ingested 4x cells into a valid OpenGFX2 4x spritesheet")
    p_cmp.add_argument("--workdir", required=True, help="Working directory created by `extract`")
    p_cmp.add_argument("--output", default=None, help="Output 4x *_32bpp.png path")
    p_cmp.add_argument("--alpha", action="store_true", help="Compose RGBA spritesheet")
    p_cmp.add_argument("--fallback-ref", action="store_true", help="Use 4x nearest-neighbor ref for missing cells")
    p_cmp.set_defaults(func=cmd_compose)

    p_val = sub.add_parser("validate", help="Run automated QA checks and generate comparison preview")
    p_val.add_argument("--workdir", required=True, help="Working directory created by `extract`")
    p_val.add_argument("--sheet", default=None, help="Path to composed 4x sheet (defaults to workdir/composed_4x_32bpp.png)")
    p_val.set_defaults(func=cmd_validate)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
