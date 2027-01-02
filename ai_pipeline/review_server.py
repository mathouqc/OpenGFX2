#!/usr/bin/env python3
"""
Mobile-first Web QA & Comparison Server for OpenGFX2 High Def (32bpp 4x).

Allows reviewing original 1x sprites side-by-side / swipe / blink against
4x 32bpp sprites from any phone or desktop browser on the local network,
with live OpenTTD recolouring (1CC, 2CC, STRUCT, Toyland bridges, selectors,
crash) and live DOS palette animation (water, fire, flashing crossing lights).

Zero extra dependencies beyond the project's `.venv` (stdlib http.server + PIL + numpy).

Usage:
  .venv\\Scripts\\python.exe -X utf8 ai_pipeline/review_server.py --host 0.0.0.0 --port 8765
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import functools
import hashlib
import io
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
BASESET_DIR = ROOT / "baseset"
GRAPHICS_DIR = ROOT / "graphics"
UI_HTML_PATH = Path(__file__).resolve().parent / "review_ui.html"
HUB_HTML_PATH = Path(__file__).resolve().parent / "review_hub.html"
INGAME_HTML_PATH = Path(__file__).resolve().parent / "review_ingame.html"
CSS_PATH = Path(__file__).resolve().parent / "review.css"
MEASURES_PATH = ROOT / "ai_pipeline" / "tmp" / "review_measures.json"
MEASURES_VERSION = 1  # raise it when the way of measuring changes
INGAME_DIR = ROOT / "ai_pipeline" / "tmp" / "ingame"  # written by ingame/shots.py

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(GRAPHICS_DIR) not in sys.path:
    sys.path.insert(0, str(GRAPHICS_DIR))

from ai_pipeline.inventory_hd import (  # noqa: E402
    BASESET_PNMLS,
    classify_block,
    extract_balanced_block,
    preprocess_32ez_lines,
    strip_comments,
)
from tools import openttd_palette, openttd_palette_animated  # noqa: E402

IDX_1CC = set(range(198, 206))
IDX_2CC = set(range(80, 88))
IDX_ANIM = set(openttd_palette_animated)
IDX_STRUCT = set(range(0x46, 0x50))  # 70..79
IDX_TOYLAND_STRUCT = set(range(0x90, 0x9A))  # 144..153


# ---------------------------------------------------------------------------
# Safe NML Template Evaluator (extracts exact [x, y, w, h, ox, oy] boxes)
# ---------------------------------------------------------------------------

def _safe_eval_int(expr: str, env: Dict[str, int]) -> int:
    """Safely evaluate simple NML integer arithmetic expressions."""
    expr = expr.strip()
    if not expr:
        return 0
    if expr in ("NOCROP", "ANIM", "NOANIM", "CROP"):
        return 0
    # Replace identifiers with their integer values
    def repl(m: re.Match) -> str:
        tok = m.group(0)
        if tok == "int":
            return "int"
        if tok in env:
            return str(env[tok])
        return "0"

    substituted = re.sub(r"\b[A-Za-z_][A-Za-z0-9_]*\b", repl, expr)
    # Allow ONLY digits, whitespace, parentheses, arithmetic operators, and int()
    check = substituted.replace("int", "")
    if re.search(r"[^0-9+\-*/().\s]", check):
        return 0
    try:
        val = eval(substituted, {"__builtins__": {}}, {"int": int})
        return int(val)
    except Exception:
        return 0


def _split_top_level_commas(s: str) -> List[str]:
    parts: List[str] = []
    cur: List[str] = []
    depth = 0
    in_str = False
    for ch in s:
        if ch == '"':
            in_str = not in_str
            cur.append(ch)
        elif not in_str:
            if ch == "(":
                depth += 1
                cur.append(ch)
            elif ch == ")":
                depth -= 1
                cur.append(ch)
            elif ch == "," and depth == 0:
                parts.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        parts.append(tail)
    return parts


def expand_nml_sprites(
    body: str,
    templates: Dict[str, Tuple[List[str], str]],
    env: Optional[Dict[str, int]] = None,
    depth: int = 0,
) -> List[Dict[str, Any]]:
    """Expand an NML sprite block body into concrete sprite rectangles."""
    if depth > 14:
        return []
    env = env or {}
    out: List[Dict[str, Any]] = []

    # Strip recolour_sprite { ... } blocks
    pos = 0
    cleaned_parts = []
    for m in re.finditer(r"\brecolour_sprite\s*\{", body):
        if m.start() < pos:
            continue
        cleaned_parts.append(body[pos : m.start()])
        _, end_idx = extract_balanced_block(body, m.end() - 1)
        pos = end_idx + 1
    cleaned_parts.append(body[pos:])
    rest = "".join(cleaned_parts)

    # Iterate through direct [...] entries and template(...) calls in source order
    token_pat = re.compile(r'\[([^\]]+)\]|([A-Za-z_][A-Za-z0-9_]*)\s*\(([^()]*)\)')
    # Handle nested parens inside template call args via manual scan
    i = 0
    n = len(rest)
    while i < n:
        ch = rest[i]
        if ch == "[":
            end = rest.find("]", i + 1)
            if end == -1:
                break
            inner = rest[i + 1 : end]
            parts = _split_top_level_commas(inner)
            if len(parts) >= 4:
                x = _safe_eval_int(parts[0], env)
                y = _safe_eval_int(parts[1], env)
                w = _safe_eval_int(parts[2], env)
                h = _safe_eval_int(parts[3], env)
                ox = _safe_eval_int(parts[4], env) if len(parts) > 4 else 0
                oy = _safe_eval_int(parts[5], env) if len(parts) > 5 else 0
                override_png = ""
                for p in parts[4:]:
                    qm = re.search(r'"([^"]+\.png)"', p)
                    if qm:
                        override_png = qm.group(1)
                if w > 0 and h > 0:
                    out.append(
                        {"x": x, "y": y, "w": w, "h": h, "ox": ox, "oy": oy, "png": override_png}
                    )
            i = end + 1
        elif ch.isalpha() or ch == "_":
            m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(", rest[i:])
            if m:
                name = m.group(1)
                arg_start = i + m.end()
                pdepth = 1
                j = arg_start
                while j < n and pdepth > 0:
                    if rest[j] == "(":
                        pdepth += 1
                    elif rest[j] == ")":
                        pdepth -= 1
                    j += 1
                arg_str = rest[arg_start : j - 1]
                if name != "template_empty" and name in templates:
                    param_names, tbody = templates[name]
                    raw_args = _split_top_level_commas(arg_str)
                    child_env = {}
                    for pname, aval in zip(param_names, raw_args):
                        child_env[pname] = _safe_eval_int(aval, env)
                    out.extend(expand_nml_sprites(tbody, templates, child_env, depth + 1))
                i = j
            else:
                i += 1
        else:
            i += 1
    return out


# ---------------------------------------------------------------------------
# OpenTTD Recolour Tables & Palette Metadata
# ---------------------------------------------------------------------------

def _range_map(src_start: int, src_end: int, dst_start: int) -> Dict[int, int]:
    return {src_start + k: dst_start + k for k in range(src_end - src_start + 1)}


def build_palette_and_recolours() -> dict:
    """Return exact OpenTTD DOS palette + 1CC/2CC/STRUCT/Toyland/Selector/Crash tables."""
    pal = [
        [openttd_palette["r"][i], openttd_palette["g"][i], openttd_palette["b"][i]]
        for i in range(256)
    ]

    # Exact 16 OpenTTD company colour ramps (from baseset/nml/base/base-0775-recolor.pnml)
    cc_ramps = {
        "Dark Blue (Default)": [0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD],
        "Pale Green": [0x60 + i for i in range(8)],
        "Pink": [0x2A + i for i in range(8)],
        "Yellow": [0x3E + i for i in range(8)],
        "Red": [0xB3, 0xB4, 0xB5, 0xB6, 0xB7, 0xA4, 0xA5, 0xA6],
        "Light Blue": [0x9A + i for i in range(8)],
        "Green": [0x52, 0x53, 0x54, 0x55, 0xCE, 0xCF, 0xD0, 0xD1],
        "Dark Green": [0x58 + i for i in range(8)],
        "Blue": [0x92 + i for i in range(8)],
        "Cream": [0x72 + i for i in range(8)],
        "Mauve": [0x80 + i for i in range(8)],
        "Purple": [0x88 + i for i in range(8)],
        "Orange": [0x40, 0xC0, 0xC1, 0xC2, 0xC3, 0xC4, 0xC5, 0x27],
        "Brown": [0x20 + i for i in range(8)],
        "Grey": [0x04 + i for i in range(8)],
        "White": [0x08 + i for i in range(8)],
    }

    # Exact STRUCT & Toyland bridge recolour maps (from base-0775-recolor.pnml & extra-plus-toyland-bridge-recolour.pnml)
    struct_maps: Dict[str, Dict[str, int]] = {
        "None": {},
        "STRUCT Blue": {str(k): v for k, v in ({0x46: 0x90, **_range_map(0x47, 0x4F, 0x90)}).items()},
        "STRUCT Brown": {str(k): v for k, v in ({**_range_map(0x46, 0x4D, 0x68), 0x4E: 0x25, 0x4F: 0x26}).items()},
        "STRUCT White": {str(k): v for k, v in ({0x47: 0x03, 0x48: 0x05, 0x49: 0x07, 0x4A: 0x08, **_range_map(0x4B, 0x4F, 0x0A)}).items()},
        "STRUCT Red": {str(k): v for k, v in ({**_range_map(0x47, 0x4A, 0xB2), **_range_map(0x4B, 0x4F, 0xA2)}).items()},
        "STRUCT Green": {str(k): v for k, v in ({0x47: 0x60, **_range_map(0x48, 0x4F, 0x60)}).items()},
        "STRUCT Concrete": {str(k): v for k, v in ({**_range_map(0x47, 0x4E, 0x10), 0x4F: 0x0E}).items()},
        "STRUCT Yellow": {str(k): v for k, v in (_range_map(0x46, 0x4F, 0x3C)).items()},
        "Toyland Bridge Teal": {
            str(k): v
            for k, v in (
                {
                    **_range_map(0x46, 0x4D, 0x9A),
                    0x4E: 0xD2,
                    0x4F: 0x0F,
                    **_range_map(0x90, 0x97, 0x9A),
                    0x98: 0xD2,
                    0x99: 0x0F,
                }
            ).items()
        },
        "Toyland Bridge Pink": {
            str(k): v
            for k, v in (
                {
                    0x46: 0x2A,
                    0x47: 0x2B,
                    **_range_map(0x48, 0x4F, 0xA2),
                    0x90: 0x2A,
                    0x91: 0x2B,
                    **_range_map(0x92, 0x99, 0xA2),
                }
            ).items()
        },
        "Toyland Bridge White": {
            str(k): v
            for k, v in ({**_range_map(0x46, 0x4F, 0x3C), **_range_map(0x90, 0x99, 0x3C)}).items()
        },
        "Selector Red": {str(i): 0xB5 for i in range(1, 255)},
        "Selector Blue": {str(i): 0x9E for i in range(1, 255)},
        "Selector White": {str(i): 0x0F for i in range(1, 255)},
        "Selector Cyan": {str(i): 0xD2 for i in range(1, 255)},
        "Crashed (Dark)": {str(i): max(1, min(9, (i % 8) + 1)) for i in range(1, 215)},
    }

    # Exact OpenTTD DOS palette animation cycles
    anim_cycles = [
        {"name": "Water A (245..249)", "indices": [245, 246, 247, 248, 249], "period_ms": 220},
        {"name": "Water B (250..254)", "indices": [250, 251, 252, 253, 254], "period_ms": 220},
        {"name": "Fire Dark (227..231)", "indices": [227, 228, 229, 230, 231], "period_ms": 180},
        {"name": "Fire Bright (232..238)", "indices": [232, 233, 234, 235, 236, 237, 238], "period_ms": 140},
        {"name": "Flashing Red (239..240)", "indices": [239, 240], "period_ms": 350},
        {"name": "Flashing Beacon (241..244)", "indices": [241, 242, 243, 244], "period_ms": 260},
    ]

    return {
        "dos_palette": pal,
        "cc_ramps": cc_ramps,
        "struct_maps": struct_maps,
        "anim_cycles": anim_cycles,
    }


# ---------------------------------------------------------------------------
# Catalog Indexing (PNML HD blocks + git-changed detection + AI tmp batches)
# ---------------------------------------------------------------------------

def get_changed_hd_blocks() -> tuple[set[tuple[str, str]], set[str]]:
    """Return (changed_block_keys, changed_files) from working tree diff (or since the official version if clean).

    changed_block_keys contains (rel_pnml, block_id) pairs for every newly added or modified
    `#32 #ez alternative_sprites(<block_id>, ...)` line so Phase 0 / PR review only surfaces
    actually touched sprite blocks rather than unrelated blocks in the same .pnml file.
    """
    git_base = ["git", "-c", "filter.lfs.process=", "-c", "filter.lfs.clean=", "-c", "filter.lfs.smudge="]
    pat_alt = re.compile(r"alternative_sprites\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*,")

    def parse_diff(diff_args: list[str]) -> tuple[set[tuple[str, str]], set[str]]:
        res = subprocess.run(
            git_base + diff_args,
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        blocks: set[tuple[str, str]] = set()
        files: set[str] = set()
        if res.returncode != 0:
            return blocks, files
        cur_file = ""
        for line in res.stdout.splitlines():
            if line.startswith("+++ b/"):
                cur_file = line[6:].strip()
                if cur_file.endswith(".pnml"):
                    files.add(cur_file)
            elif line.startswith("+") and not line.startswith("+++") and cur_file.endswith(".pnml"):
                if "#32" in line or "BIT_DEPTH_32BPP" in line:
                    m = pat_alt.search(line)
                    if m:
                        blocks.add((cur_file, m.group(1)))
        return blocks, files

    branch_res = subprocess.run(
        git_base + ["rev-parse", "--abbrev-ref", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    cur_branch = branch_res.stdout.strip() if branch_res.returncode == 0 else ""

    # In a feature worktree branched from ai-highdef, surface every block touched since ai-highdef
    # (both committed on the worktree branch and uncommitted in working tree).
    if cur_branch and cur_branch not in ("ai-highdef", "main", "HEAD"):
        wt_since_hd_blocks, wt_since_hd_files = parse_diff(["diff", "-U0", "ai-highdef", "--", "baseset/nml"])
        if wt_since_hd_blocks or wt_since_hd_files:
            return wt_since_hd_blocks, wt_since_hd_files

    wt_blocks, wt_files = parse_diff(["diff", "-U0", "--", "baseset/nml"])
    if wt_blocks or wt_files:
        return wt_blocks, wt_files
    # `main` of the fork holds our sprites too, so compare with the official repository (remote `upstream`).
    for official in ("upstream/main", "main"):
        blocks, files = parse_diff(["diff", "-U0", f"{official}...HEAD", "--", "baseset/nml"])
        if blocks or files:
            break
    return blocks, files


def write_json(path: Path, data: Any) -> None:
    """Replace a file in one step: if anything fails, the old one stays whole."""
    content = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(path.name + ".new")
    draft.write_bytes(content)
    os.replace(draft, path)


def measure_colour_gap(old_rgb: np.ndarray, old_opaque: np.ndarray, new_rgb: np.ndarray, new_opaque: np.ndarray) -> dict:
    """Shrink a 4x sprite to 1x and compare its colours with the 1x sprite, on the pixels that both have.

    `colour_gap` is the mean RGB difference (0 = same colours, 255 = black against white). `lightness_gap` is the mean
    signed one: above 0 the 4x is lighter. The idea comes from compare_zoom.py of SLOPenGFX 2 High Res (Siupahc, GPL v2 or later).
    """
    height = min(old_opaque.shape[0], new_opaque.shape[0] // 4)
    width = min(old_opaque.shape[1], new_opaque.shape[1] // 4)
    opaque = new_opaque[: height * 4, : width * 4]
    colours = new_rgb[: height * 4, : width * 4].astype(np.float64) * opaque[..., None]
    covered = opaque.reshape(height, 4, width, 4).sum((1, 3))
    shared = (covered >= 8) & old_opaque[:height, :width]
    if not shared.any():
        return {"colour_gap": None, "lightness_gap": None}
    shrunk = colours.reshape(height, 4, width, 4, 3).sum((1, 3))[shared] / covered[shared][:, None]
    difference = shrunk - old_rgb[:height, :width][shared]
    return {"colour_gap": round(float(np.abs(difference).mean()), 1), "lightness_gap": round(float(difference.mean()), 1)}


def _is_empty(cell: Image.Image) -> bool:
    """Nothing but transparent pixels or the blue of the background."""
    pixels = np.array(cell.convert("RGBA"))
    return bool(((pixels[..., 3] == 0) | (pixels[..., :3] == (0, 0, 255)).all(-1)).all())


def source_sheet(finished: str) -> str:
    """The sheet that a generated one is made from: .._rm32bpp.png -> .._32bpp.png."""
    return re.sub(r"_(rm32bpp|bt32bpp|8bpp)\.png$", "_32bpp.png", finished)


class SpriteCatalog:
    def __init__(self, reviews_path: Path):
        self.reviews_path = reviews_path
        self.items: Dict[str, dict] = {}
        self.ordered_uids: List[str] = []
        self.img_cache: Dict[str, Tuple[int, Image.Image]] = {}
        self.reviews: Dict[str, dict] = self._load_reviews()
        self.palette_meta = build_palette_and_recolours()
        self.palette_rgb = np.array([colour[:3] for colour in self.palette_meta["dos_palette"]], dtype=np.float64)
        self.measures: Dict[str, dict] = {}
        self.measures_done = False
        self.measuring = threading.Lock()
        self.saving = threading.Lock()
        self.fingerprints: Dict[str, tuple] = {}
        self.index_all()

    def _load_reviews(self) -> Dict[str, dict]:
        if self.reviews_path.is_file():
            try:
                return json.loads(self.reviews_path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def set_review(self, uid: str, review: Optional[dict]) -> None:
        """Store or remove the review of a block; memory changes only once the file is written."""
        with self.saving:
            reviews = dict(self.reviews)
            if review is None:
                reviews.pop(uid, None)
            else:
                reviews[uid] = review
            write_json(self.reviews_path, reviews)
            self.reviews = reviews

    def record_decision(self, uid: str, review: dict) -> None:
        """Store what the reviewer chose. A block put back to review keeps its entry, or it would leave the list once committed."""
        nothing_said = review["status"] == "pending" and not review["note"] and not review["tags"]
        if nothing_said and uid not in self.reviews:
            return
        self.set_review(uid, {**review, "updated_at": datetime.now(timezone.utc).isoformat()})

    def _sheets_to_fingerprint(self, uid: str) -> List[str]:
        """Source sheets of a block: they do not change when only the build runs again."""
        item = self.items[uid]
        finished = {item["hd_png"], *(self._resolve_png(box["png"]) for box in item["boxes_4x"] if box.get("png"))}
        sheets = []
        for sheet in sorted(finished):
            source = source_sheet(sheet)
            mask = source.replace("_32bpp.png", "_palmask.png")
            sheets += [name for name in (source, mask) if (ROOT / name).is_file()] or [sheet]
        return sheets

    def image_of(self, uid: str) -> str:
        """Fingerprint of the 4x pixels of a block: it changes with them, but not with the other blocks of the sheet."""
        return self._images_of(uid)[0]

    def is_image_of(self, uid: str, image: str) -> bool:
        """Whether a block still has the pixels of this fingerprint. A sheet may have got its first mask since, for other blocks."""
        return image in self._images_of(uid)

    def _images_of(self, uid: str) -> Tuple[str, str]:
        """The fingerprint of a block, and the one it has when empty masks are left out."""
        sheets = self._sheets_to_fingerprint(uid)
        version = [(sheet, (ROOT / sheet).stat().st_mtime_ns if (ROOT / sheet).is_file() else 0) for sheet in sheets]
        boxes = self.items[uid]["boxes_4x"]
        version.append([(box["x"], box["y"], box["w"], box["h"]) for box in boxes])
        known = self.fingerprints.get(uid)
        if known and known[0] == version:
            return known[1]
        digest, without_empty_masks = hashlib.sha1(), hashlib.sha1()
        for sheet in sheets:
            picture = self._open_image_cached(sheet)
            if picture is None:
                continue
            stem = re.sub(r"_[^_]*$", "", sheet)
            for box in boxes:
                if box.get("png") and re.sub(r"_[^_]*$", "", self._resolve_png(box["png"])) != stem:
                    continue
                cell = picture.crop((box["x"], box["y"], box["x"] + box["w"], box["y"] + box["h"]))
                content = f"{cell.size}{cell.mode}".encode() + cell.tobytes()
                digest.update(content)
                if not (sheet.endswith("_palmask.png") and _is_empty(cell)):
                    without_empty_masks.update(content)
        self.fingerprints[uid] = (version, (digest.hexdigest()[:16], without_empty_masks.hexdigest()[:16]))
        return self.fingerprints[uid][1]

    def review_of(self, uid: str) -> Tuple[dict, bool]:
        """The review of a block, and whether its pixels changed since. An approval is only worth something for the
        pixels that were approved: once they change, the block waits for a review again."""
        review = self.reviews.get(uid) or {}
        status = review.get("status")
        if status not in ("approved", "rejected"):
            return review, False
        if review.get("image"):
            changed = not self.is_image_of(uid, review["image"])
        else:  # reviews from before the fingerprints
            item = self.items[uid]
            changed = status == "rejected" and _files_newer_than(ROOT, [item["hd_png"], item["hd_mask_png"]], _parse_iso_ts(review.get("updated_at")))[0]
        if changed and status == "approved":
            return {**review, "status": "pending"}, True
        return review, changed

    def to_look_at(self, uid: str) -> bool:
        """Blocks of the current work, and any other that was put back to review or whose pixels changed since its review."""
        review, changed = self.review_of(uid)
        return self.items[uid]["changed_in_branch"] or changed or review.get("status") == "pending"

    def _open_image_cached(self, rel_from_root: str) -> Optional[Image.Image]:
        p = ROOT / rel_from_root
        if not p.is_file():
            self.img_cache.pop(rel_from_root, None)
            return None
        mtime_ns = p.stat().st_mtime_ns
        cached = self.img_cache.get(rel_from_root)
        if cached is not None and cached[0] == mtime_ns:
            return cached[1]
        im = Image.open(p)
        im.load()
        # Keep memory bounded (~120 sheets max in cache)
        if len(self.img_cache) > 120:
            self.img_cache.pop(next(iter(self.img_cache)))
        self.img_cache[rel_from_root] = (mtime_ns, im)
        return im

    def _resolve_png(self, png_from_baseset: str) -> str:
        if not png_from_baseset:
            return ""
        p = (BASESET_DIR / png_from_baseset).resolve()
        try:
            return p.relative_to(ROOT).as_posix()
        except ValueError:
            return str(p)

    def index_all(self) -> None:
        self.items.clear()
        self.ordered_uids.clear()
        changed_blocks, changed_files = get_changed_hd_blocks()

        block_pattern = re.compile(
            r"\b(base_graphics|replacenew|replace|font_glyph|spriteset|alternative_sprites)\b"
            r"(?:\s+([A-Za-z_][A-Za-z0-9_]*))?\s*\(([^)]*)\)\s*\{"
        )

        occ_counter: Dict[str, int] = defaultdict(int)

        for grf_name, pnml_path in BASESET_PNMLS:
            tagged_lines = preprocess_32ez_lines(pnml_path)
            lines_only = [l for _, l in tagged_lines]
            sources_by_line = [s for s, _ in tagged_lines]
            full_text = strip_comments("\n".join(lines_only))

            line_starts = [0]
            for line in full_text.split("\n"):
                line_starts.append(line_starts[-1] + len(line) + 1)

            def line_index_at(char_idx: int) -> int:
                lo, hi = 0, len(sources_by_line) - 1
                while lo <= hi:
                    mid = (lo + hi) // 2
                    if line_starts[mid] <= char_idx < line_starts[mid + 1]:
                        return mid
                    elif char_idx < line_starts[mid]:
                        hi = mid - 1
                    else:
                        lo = mid + 1
                return len(sources_by_line) - 1

            def clean_comment(raw: str) -> str:
                s = raw.lstrip("/").strip()
                # Strip leading sprite ID or range like "3092-3283 " or "3920 "
                s = re.sub(r"^\d+(?:\s*[-–]\s*\d+)?\s*[:\-]?\s*", "", s).strip()
                return s

            def extract_description(line_idx: int, src_file: str, base_png: str) -> str:
                raw_line = lines_only[line_idx] if 0 <= line_idx < len(lines_only) else ""
                inline = ""
                if "//" in raw_line:
                    # Ignore commented-out NML lines or URLs
                    after = raw_line.split("//", 1)[1].strip()
                    if after and not after.startswith(("#", "alternative_sprites", "base_graphics", "template_")):
                        inline = clean_comment(after)

                # Look immediately above for a direct block comment
                direct_prev = ""
                j = line_idx - 1
                while j >= 0 and sources_by_line[j] == src_file:
                    s = lines_only[j].strip()
                    if not s:
                        break
                    if s.startswith("//"):
                        cand = clean_comment(s)
                        if cand and not cand.startswith(("#", "alternative_sprites", "base_graphics", "template_")):
                            direct_prev = cand
                        break
                    if s.startswith("#"):
                        j -= 1
                        continue
                    break

                # Look further up in the same file for a section header comment (top of file or after blank line)
                section = ""
                k = line_idx - 1
                while k >= 0 and sources_by_line[k] == src_file and (line_idx - k) <= 80:
                    s = lines_only[k].strip()
                    if s.startswith("//"):
                        is_header = (k == 0 or sources_by_line[k - 1] != src_file or not lines_only[k - 1].strip())
                        if is_header:
                            cand = clean_comment(s)
                            if cand and not cand.startswith(("#", "alternative_sprites", "base_graphics", "template_")):
                                section = cand
                                break
                    k -= 1

                primary = inline or direct_prev
                if primary and section and section.lower() not in primary.lower() and primary.lower() not in section.lower():
                    return f"{primary} — {section}"
                if primary:
                    return primary
                if section:
                    return section
                if base_png:
                    stem = Path(base_png).stem
                    stem = re.sub(r"_(8bpp|32bpp|bt32bpp|rm32bpp)$", "", stem)
                    return stem.replace("_", " ")
                return ""

            # Collect templates with parameter lists
            templates: Dict[str, Tuple[List[str], str]] = {}
            for tm in re.finditer(r"\btemplate\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)\s*\{", full_text):
                tname = tm.group(1)
                params = [p.strip() for p in tm.group(2).split(",") if p.strip()]
                tbody, _ = extract_balanced_block(full_text, tm.end() - 1)
                templates[tname] = (params, tbody)

            blocks_by_id: Dict[str, List[dict]] = defaultdict(list)
            grf_blocks: List[dict] = []

            for m in block_pattern.finditer(full_text):
                kind = m.group(1)
                explicit_name = m.group(2)
                args_str = m.group(3)
                body, _ = extract_balanced_block(full_text, m.end() - 1)
                blk_line_idx = line_index_at(m.start())
                src_file = sources_by_line[blk_line_idx]
                quoted = re.findall(r'"([^"]*)"', args_str)
                args_parts = [p.strip() for p in args_str.split(",")]

                if kind == "alternative_sprites":
                    target_id = args_parts[0] if args_parts else ""
                    zoom = args_parts[1] if len(args_parts) > 1 else ""
                    depth = args_parts[2] if len(args_parts) > 2 else ""
                    if zoom == "ZOOM_LEVEL_IN_4X" and depth == "BIT_DEPTH_32BPP" and target_id in blocks_by_id:
                        blk = blocks_by_id[target_id][-1]
                        blk["hd_png"] = self._resolve_png(quoted[0] if quoted else "")
                        blk["hd_mask_png"] = self._resolve_png(quoted[1] if len(quoted) > 1 else "")
                        blk["hd_body"] = body
                    continue

                if kind == "font_glyph":
                    continue

                block_id = (explicit_name or (args_parts[0] if args_parts else "unnamed")) if kind == "spriteset" else (explicit_name or "unnamed")
                base_png_raw = quoted[0] if quoted else ""
                category, is_param, is_font = classify_block(src_file, base_png_raw, kind)
                if is_font:
                    continue

                base_png = self._resolve_png(base_png_raw)
                key_base = f"{grf_name}:{src_file}:{block_id}"
                occ = occ_counter[key_base]
                occ_counter[key_base] += 1
                uid = key_base if occ == 0 else f"{key_base}#{occ}"

                blk = {
                    "uid": uid,
                    "grf": grf_name,
                    "source_file": src_file,
                    "block_id": block_id,
                    "description": extract_description(blk_line_idx, src_file, base_png),
                    "category": category,
                    "is_param_variant": is_param,
                    "changed_in_branch": ((src_file, block_id) in changed_blocks) if changed_blocks else (src_file in changed_files),
                    "base_png": base_png,
                    "base_body": body,
                    "hd_png": "",
                    "hd_mask_png": "",
                    "hd_body": "",
                    "templates": templates,
                }
                blocks_by_id[block_id].append(blk)
                grf_blocks.append(blk)

            for blk in grf_blocks:
                if not blk["hd_png"]:
                    continue
                boxes_1x = expand_nml_sprites(blk["base_body"], blk["templates"])
                boxes_4x = expand_nml_sprites(blk["hd_body"], blk["templates"])
                if not boxes_1x or not boxes_4x:
                    continue
                count = min(len(boxes_1x), len(boxes_4x))
                # A mask on a _bt32bpp sheet only says which pixels the palette animates; the others keep their true colours.
                mode = "rm32bpp" if blk["hd_mask_png"] and not blk["hd_png"].endswith("_bt32bpp.png") else "bt32bpp"
                item = {
                    "uid": blk["uid"],
                    "grf": blk["grf"],
                    "source_file": blk["source_file"],
                    "block_id": blk["block_id"],
                    "description": blk.get("description", ""),
                    "category": blk["category"],
                    "is_param_variant": blk["is_param_variant"],
                    "changed_in_branch": blk["changed_in_branch"],
                    "mode": mode,
                    "base_png": blk["base_png"],
                    "hd_png": blk["hd_png"],
                    "hd_mask_png": blk["hd_mask_png"],
                    "sprite_count": count,
                    "boxes_1x": boxes_1x[:count],
                    "boxes_4x": boxes_4x[:count],
                    "is_staging_ai": False,
                }
                self.items[blk["uid"]] = item
                self.ordered_uids.append(blk["uid"])

        # Also index any staging AI batches in ai_pipeline/tmp/*/manifest.json
        tmp_dir = ROOT / "ai_pipeline" / "tmp"
        if tmp_dir.is_dir():
            for mf_path in sorted(tmp_dir.glob("*/manifest.json")):
                try:
                    mf = json.loads(mf_path.read_text(encoding="utf-8"))
                    batch = mf_path.parent.name
                    composed = mf_path.parent / "composed_4x_32bpp.png"
                    if not composed.is_file():
                        continue
                    src1x = mf["source_sheet_1x"]
                    src1x_8 = src1x.replace("_32bpp.png", "_8bpp.png")
                    if not (ROOT / src1x_8).is_file():
                        src1x_8 = src1x
                    boxes_1x = []
                    boxes_4x = []
                    for sp in mf["sprites"]:
                        x0, y0, x1, y1 = sp["bbox_1x"]
                        boxes_1x.append({"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0, "ox": 0, "oy": 0, "png": ""})
                        bx0, by0, bx1, by1 = sp["bbox_4x"]
                        boxes_4x.append({"x": bx0, "y": by0, "w": bx1 - bx0, "h": by1 - by0, "ox": 0, "oy": 0, "png": ""})
                    uid = f"staging:{batch}"
                    self.items[uid] = {
                        "uid": uid,
                        "grf": "ai_staging",
                        "source_file": mf_path.relative_to(ROOT).as_posix(),
                        "block_id": batch,
                        "category": f"AI Staging - {mf.get('category', 'batch')}",
                        "is_param_variant": False,
                        "changed_in_branch": True,
                        "mode": "bt32bpp",
                        "base_png": src1x_8,
                        "hd_png": composed.relative_to(ROOT).as_posix(),
                        "hd_mask_png": "",
                        "sprite_count": len(boxes_1x),
                        "boxes_1x": boxes_1x,
                        "boxes_4x": boxes_4x,
                        "is_staging_ai": True,
                    }
                    self.ordered_uids.insert(0, uid)
                except Exception:
                    continue

    def get_catalog_summary(self) -> dict:
        blocks_out = []
        cats = set()
        for uid in self.ordered_uids:
            it = self.items[uid]
            cats.add(it["category"])
            rev, needs_rereview = self.review_of(uid)
            blocks_out.append(
                {
                    "uid": uid,
                    "grf": it["grf"],
                    "source_file": it["source_file"],
                    "block_id": it["block_id"],
                    "description": it.get("description", ""),
                    "category": it["category"],
                    "is_param_variant": it["is_param_variant"],
                    "changed_in_branch": self.to_look_at(uid),
                    "is_staging_ai": it["is_staging_ai"],
                    "mode": it["mode"],
                    "sprite_count": it["sprite_count"],
                    "base_png": it["base_png"],
                    "hd_png": it["hd_png"],
                    "needs_rereview": needs_rereview,
                    "review": rev,
                }
            )
        return {
            "total_blocks": len(blocks_out),
            "changed_blocks": sum(1 for b in blocks_out if b["changed_in_branch"]),
            "categories": sorted(cats),
            "blocks": blocks_out,
        }

    def get_sprite_payload(self, uid: str, idx: int) -> dict:
        if uid not in self.items:
            raise KeyError(f"Unknown uid: {uid}")
        it = self.items[uid]
        idx = max(0, min(idx, it["sprite_count"] - 1))
        b1 = it["boxes_1x"][idx]
        b4 = it["boxes_4x"][idx]

        p1 = self._resolve_png(b1["png"]) if b1.get("png") else it["base_png"]
        p4 = self._resolve_png(b4["png"]) if b4.get("png") else it["hd_png"]
        pm4 = it["hd_mask_png"]

        im1 = self._open_image_cached(p1)
        im4 = self._open_image_cached(p4)
        imm4 = self._open_image_cached(pm4) if pm4 else None

        if im1 is None or im4 is None:
            raise FileNotFoundError(f"Missing sprite sheet(s): 1x={p1} ({im1 is not None}), 4x={p4} ({im4 is not None})")

        def safe_crop(img: Image.Image, box: dict) -> Image.Image:
            x0 = max(0, min(box["x"], img.width - 1))
            y0 = max(0, min(box["y"], img.height - 1))
            x1 = max(x0 + 1, min(box["x"] + box["w"], img.width))
            y1 = max(y0 + 1, min(box["y"] + box["h"], img.height))
            return img.crop((x0, y0, x1, y1))

        c1 = safe_crop(im1, b1)
        c4 = safe_crop(im4, b4)

        # Extract 1x DOS palette indices (for authentic recolouring & animation simulation)
        if c1.mode == "P":
            idx1_arr = np.array(c1, dtype=np.uint8)
        else:
            # Fallback if staging sheet is 32bpp RGB
            from tools import openttd_palettise
            idx1_arr = np.array(openttd_palettise(c1.convert("RGB")), dtype=np.uint8)

        uniq1 = set(int(v) for v in np.unique(idx1_arr))
        diag = {
            "orig_has_1cc": bool(uniq1 & IDX_1CC),
            "orig_has_2cc": bool(uniq1 & IDX_2CC),
            "orig_has_anim": bool(uniq1 & IDX_ANIM),
            "orig_has_struct": bool(uniq1 & IDX_STRUCT),
            "orig_has_toyland_struct": bool(uniq1 & IDX_TOYLAND_STRUCT),
            "hd_has_1cc": False,
            "hd_has_2cc": False,
            "hd_has_anim": False,
            "hd_has_struct": False,
            "hd_has_toyland_struct": False,
            "iou": None,
            "warnings": [],
        }

        # Upscale 1x foreground mask to 4x sprite dimensions for exact IoU computation
        orig_fg_4x = np.array(
            Image.fromarray((idx1_arr != 0).astype(np.uint8) * 255).resize((c4.width, c4.height), Image.Resampling.NEAREST)
        ) > 0

        payload: Dict[str, Any] = {
            "uid": uid,
            "idx": idx,
            "sprite_count": it["sprite_count"],
            "mode": it["mode"],
            "box1x": b1,
            "box4x": b4,
            "orig_w": int(idx1_arr.shape[1]),
            "orig_h": int(idx1_arr.shape[0]),
            "orig_idx_b64": base64.b64encode(idx1_arr.tobytes()).decode("ascii"),
            "hd_w": int(c4.width),
            "hd_h": int(c4.height),
        }

        if it["mode"] == "rm32bpp" and imm4 is not None:
            cm4 = safe_crop(imm4, b4)
            idx4_arr = np.array(cm4, dtype=np.uint8)
            rm4_rgba = np.array(c4.convert("RGBA"), dtype=np.uint8)
            # Brightness remainder channel (R==G==B in _rm32bpp.png) + alpha
            rm_v = rm4_rgba[:, :, 0]
            rm_a = rm4_rgba[:, :, 3]
            # Resize safety if mask & rm differ by 1px
            if idx4_arr.shape != rm_v.shape:
                cm4 = cm4.resize(c4.size, Image.Resampling.NEAREST)
                idx4_arr = np.array(cm4, dtype=np.uint8)

            uniq4 = set(int(v) for v in np.unique(idx4_arr))
            diag["hd_has_1cc"] = bool(uniq4 & IDX_1CC)
            diag["hd_has_2cc"] = bool(uniq4 & IDX_2CC)
            diag["hd_has_anim"] = bool(uniq4 & IDX_ANIM)
            diag["hd_has_struct"] = bool(uniq4 & IDX_STRUCT)
            diag["hd_has_toyland_struct"] = bool(uniq4 & IDX_TOYLAND_STRUCT)

            hd_fg = (idx4_arr != 0) & (rm_a > 0)
            # Same colours as the page: the mask gives the hue, the remainder channel the brightness.
            hd_rgb = self.palette_rgb[idx4_arr]
            strongest = hd_rgb.max(2)
            wanted = np.clip(strongest + rm_v.astype(np.float64) - 128, 0, 255)
            hd_rgb = np.where(strongest[..., None] > 0, hd_rgb * (wanted / np.maximum(strongest, 1))[..., None], wanted[..., None])
            inter = int(np.logical_and(orig_fg_4x, hd_fg).sum())
            union = int(np.logical_or(orig_fg_4x, hd_fg).sum())
            diag["iou"] = round(inter / max(1, union), 3)

            payload["hd_mask_idx_b64"] = base64.b64encode(idx4_arr.tobytes()).decode("ascii")
            payload["hd_rm_val_b64"] = base64.b64encode(rm_v.tobytes()).decode("ascii")
            payload["hd_rm_alpha_b64"] = base64.b64encode(rm_a.tobytes()).decode("ascii")
        else:
            # bt32bpp: true RGBA PNG (convert magic blue to transparent if RGB staging file)
            c4_rgba = c4.convert("RGBA")
            arr4 = np.array(c4_rgba, dtype=np.uint8)
            if arr4[:, :, 3].min() == 255:
                blue = (arr4[:, :, 0] == 0) & (arr4[:, :, 1] == 0) & (arr4[:, :, 2] == 255)
                arr4[blue, 3] = 0
                c4_rgba = Image.fromarray(arr4, mode="RGBA")
            buf = io.BytesIO()
            c4_rgba.save(buf, format="PNG")
            payload["hd_rgba_png_b64"] = base64.b64encode(buf.getvalue()).decode("ascii")

            hd_fg = arr4[:, :, 3] > 0
            hd_rgb = arr4[:, :, :3]
            inter = int(np.logical_and(orig_fg_4x, hd_fg).sum())
            union = int(np.logical_or(orig_fg_4x, hd_fg).sum())
            diag["iou"] = round(inter / max(1, union), 3)

            if imm4 is not None:
                overlay = np.array(safe_crop(imm4, b4), dtype=np.uint8)
                diag["hd_has_anim"] = bool(set(np.unique(overlay).tolist()) & IDX_ANIM)
                payload["hd_overlay_idx_b64"] = base64.b64encode(overlay.tobytes()).decode("ascii")
            if diag["orig_has_anim"] and not diag["hd_has_anim"]:
                diag["warnings"].append("1x uses animated DOS indices but 4x is wired as bt32bpp (no animation mask!)")
            if diag["orig_has_1cc"] and ("/vehicles/" in p1.lower() or "/stations/" in p1.lower()):
                diag["warnings"].append("1x uses 1CC indices on a recolourable asset but 4x is wired as bt32bpp!")

        diag.update(measure_colour_gap(self.palette_rgb[idx1_arr], idx1_arr != 0, hd_rgb, hd_fg))
        payload["diagnostics"] = diag
        payload["review"] = self.review_of(uid)[0]
        payload["image"] = self.image_of(uid)
        return payload

    def _measure_block(self, uid: str) -> dict:
        found = [self.get_sprite_payload(uid, index)["diagnostics"] for index in range(self.items[uid]["sprite_count"])]
        gaps = [(one["colour_gap"], index) for index, one in enumerate(found) if one["colour_gap"] is not None]
        overlaps = [(one["iou"], index) for index, one in enumerate(found) if one["iou"] is not None]
        worst_gap, worst_gap_sprite = max(gaps, default=(None, None))
        worst_overlap, worst_overlap_sprite = min(overlaps, default=(None, None))
        return {
            "colour_gap": round(sum(gap for gap, _ in gaps) / len(gaps), 1) if gaps else None,
            "worst_colour_gap": worst_gap,
            "worst_colour_gap_sprite": worst_gap_sprite,
            "iou": round(sum(overlap for overlap, _ in overlaps) / len(overlaps), 3) if overlaps else None,
            "worst_iou": worst_overlap,
            "worst_iou_sprite": worst_overlap_sprite,
        }

    def measure_all(self) -> None:
        """Measure every block, to sort them; what did not change since the last time is read from MEASURES_PATH."""
        with self.measuring:
            self.measures_done = False
            try:
                known = json.loads(MEASURES_PATH.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                known = {}
            kept = {}
            # Blocks of the branch first: they are what the page shows at the start.
            for uid in sorted(self.ordered_uids, key=lambda uid: not self.items[uid]["changed_in_branch"]):
                item = self.items.get(uid)
                if item is None:
                    continue
                sheets = [ROOT / name for name in (item["base_png"], item["hd_png"], item["hd_mask_png"]) if name]
                version = [sheet.stat().st_mtime_ns if sheet.is_file() else 0 for sheet in sheets] + [item["sprite_count"], MEASURES_VERSION]
                entry = known.get(uid)
                if entry is None or entry["version"] != version:
                    try:
                        entry = {"version": version, "values": self._measure_block(uid)}
                    except Exception as error:  # one broken block must not stop the others; the page shows its error
                        print(f"[review] {uid} not measured: {error}", flush=True)
                        continue
                kept[uid] = entry
                self.measures[uid] = entry["values"]
            MEASURES_PATH.parent.mkdir(parents=True, exist_ok=True)
            MEASURES_PATH.write_text(json.dumps(kept), encoding="utf-8")
            self.measures_done = True


# ---------------------------------------------------------------------------
# HTTP Request Handler
# ---------------------------------------------------------------------------

def _git_run(cwd: Path, args: List[str]) -> Tuple[int, str]:
    cmd = ["git", "-c", "filter.lfs.process=", "-c", "filter.lfs.clean=", "-c", "filter.lfs.smudge="] + args
    try:
        res = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            check=False,
        )
        return res.returncode, res.stdout.strip()
    except Exception:
        return 1, ""


def _probe_review_port(port: int) -> Optional[dict]:
    url = f"http://127.0.0.1:{port}/api/meta"
    try:
        with urllib.request.urlopen(url, timeout=0.35) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                data["port"] = port
                return data
    except Exception:
        return None
    return None


def _norm_path_key(p: str) -> str:
    try:
        return str(Path(p).resolve()).replace("\\", "/").lower()
    except Exception:
        return p.replace("\\", "/").lower()


EXPECTED_PORT_HINTS = {
    "OpenGFX2": 8765,
    "OpenGFX2-wt-aircraft": 8766,
    "OpenGFX2-wt-rail": 8767,
    "OpenGFX2-wt-road-gen2": 8768,
    "OpenGFX2-wt-toyland-veh": 8769,
    "OpenGFX2-wt-signals": 8770,
    "OpenGFX2-wt-effects": 8771,
}

LABEL_HINTS = {
    "OpenGFX2": "Main (ai-highdef)",
    "OpenGFX2-wt-aircraft": "Batch A: aircraft (Toyland, disasters)",
    "OpenGFX2-wt-rail": "Batch B: trains (monorail, maglev, arctic, tropic)",
    "OpenGFX2-wt-road-gen2": "Batch C: second generation lorries",
}

BRANCH_LABEL_HINTS = {
    "ai-highdef": "Main (ai-highdef)",
    "ai-wt-aircraft": "Batch A: aircraft, water, effects",
    "ai-wt-rail": "Batch B: trains (monorail, maglev, rail)",
    "ai-wt-road-gen2": "Batch C: lorries and roads",
    "ai-wt-signals-trees": "Batch D: signals and Toyland trees",
}


def _parse_iso_ts(ts_str: Optional[str]) -> float:
    if not ts_str:
        return 0.0
    try:
        return datetime.fromisoformat(ts_str.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def _files_newer_than(root_dir: Path, rel_paths: List[str], ref_ts: float, grace_sec: float = 2.0) -> Tuple[bool, float]:
    if ref_ts <= 0.0:
        return False, 0.0
    max_m = 0.0
    for rp in rel_paths:
        if not rp:
            continue
        p = root_dir / rp
        if p.is_file():
            m = p.stat().st_mtime
            if m > max_m:
                max_m = m
    return (max_m > ref_ts + grace_sec), max_m


def _detect_worktree_rereviews_from_disk(wt_path: Path) -> Tuple[int, float, List[str]]:
    """Fallback for worktrees running an older review_server: inspect reviews_wt.json vs PNG mtimes."""
    rev_file = wt_path / "ai_pipeline" / "tmp" / "reviews_wt.json"
    if not rev_file.is_file():
        return 0, 0.0, []
    try:
        revs = json.loads(rev_file.read_text(encoding="utf-8"))
    except Exception:
        return 0, 0.0, []

    pnml_cache: Dict[str, str] = {}
    rereview_blocks: List[str] = []
    max_mtime = 0.0
    for uid, rev in revs.items():
        if not isinstance(rev, dict) or rev.get("status") != "rejected":
            continue
        rev_ts = _parse_iso_ts(rev.get("updated_at"))
        if rev_ts <= 0.0:
            continue
        parts = uid.split(":")
        if len(parts) < 3:
            continue
        src_file = parts[1]
        block_id = parts[2].split("#")[0]
        if src_file not in pnml_cache:
            p = wt_path / src_file
            pnml_cache[src_file] = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
        text = pnml_cache[src_file]
        if not text:
            continue
        m = re.search(
            rf"alternative_sprites\s*\(\s*{re.escape(block_id)}\s*,\s*ZOOM_LEVEL_IN_4X\s*,\s*BIT_DEPTH_32BPP\s*,\s*\"([^\"]+)\"(?:\s*,\s*\"([^\"]+)\")?",
            text,
        )
        if not m:
            continue
        rel_pngs: List[str] = []
        for raw_p in (m.group(1), m.group(2)):
            if not raw_p:
                continue
            resolved = (wt_path / "baseset" / raw_p).resolve()
            try:
                rel_pngs.append(resolved.relative_to(wt_path.resolve()).as_posix())
            except ValueError:
                pass
        newer, fm = _files_newer_than(wt_path, rel_pngs, rev_ts)
        if newer:
            rereview_blocks.append(block_id)
            if fm > max_mtime:
                max_mtime = fm
    return len(rereview_blocks), max_mtime, rereview_blocks


def build_hub_status(catalog: SpriteCatalog, own_port: int) -> dict:
    # 1. Discover worktrees via `git worktree list --porcelain`
    wt_paths: List[Tuple[Path, str]] = []
    rc, out = _git_run(ROOT, ["worktree", "list", "--porcelain"])
    if rc == 0 and out:
        cur_path: Optional[Path] = None
        cur_branch = ""
        for line in out.splitlines() + [""]:
            if line.startswith("worktree "):
                cur_path = Path(line[9:].strip())
                cur_branch = ""
            elif line.startswith("branch refs/heads/"):
                cur_branch = line[len("branch refs/heads/"):].strip()
            elif line == "" and cur_path is not None:
                if cur_path.is_dir():
                    wt_paths.append((cur_path, cur_branch))
                cur_path = None
                cur_branch = ""
    if not wt_paths:
        wt_paths.append((ROOT, ""))

    # 2. Probe local ports 8765..8780 concurrently for active review servers
    live_by_root: Dict[str, dict] = {}
    own_meta = build_server_meta(catalog, own_port)
    live_by_root[_norm_path_key(own_meta["root"])] = own_meta

    probe_ports = [p for p in range(8765, 8781) if p != own_port]
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(probe_ports)) as ex:
        for res in ex.map(_probe_review_port, probe_ports):
            if res and res.get("root"):
                live_by_root[_norm_path_key(res["root"])] = res

    # 3. Collect status for each worktree
    worktrees_out = []
    for idx, (wt_path, branch) in enumerate(wt_paths):
        is_main = (idx == 0)
        if not branch:
            _, branch = _git_run(wt_path, ["rev-parse", "--abbrev-ref", "HEAD"])
        _, ahead_s = _git_run(wt_path, ["rev-list", "--count", "ai-highdef..HEAD"])
        ahead = int(ahead_s) if ahead_s.isdigit() else 0
        _, status_out = _git_run(wt_path, ["status", "--short"])
        dirty_lines = [ln for ln in status_out.splitlines() if ln.strip()]
        _, last_commit = _git_run(wt_path, ["log", "-1", "--format=%h %s"])

        # Inspect ai_pipeline/tmp/* staging progress
        staging = []
        tmp_dir = wt_path / "ai_pipeline" / "tmp"
        if tmp_dir.is_dir():
            for sub in sorted(tmp_dir.iterdir()):
                if not sub.is_dir():
                    continue
                raw_dir = sub / "raw_turnarounds"
                raw_pngs = len(list(raw_dir.glob("*.png"))) if raw_dir.is_dir() else 0
                has_handoff = (sub / "codex_handoff.md").is_file()
                if raw_pngs > 0 or has_handoff or (sub / "manifest.json").is_file():
                    staging.append({"name": sub.name, "raw_pngs": raw_pngs, "has_handoff": has_handoff})

        live = live_by_root.get(_norm_path_key(str(wt_path)))
        if live is not None and "changed_rereview" not in live:
            rr_cnt, rr_mtime, rr_ids = _detect_worktree_rereviews_from_disk(wt_path)
            live = dict(live)
            live["changed_rereview"] = rr_cnt
            live["rereview_mtime_max"] = rr_mtime
            live["rereview_blocks"] = rr_ids
        worktrees_out.append({
            "name": wt_path.name,
            "label": BRANCH_LABEL_HINTS.get(branch) or LABEL_HINTS.get(wt_path.name, wt_path.name),
            "path": str(wt_path).replace("\\", "/"),
            "branch": branch,
            "is_main": is_main,
            "ahead_ai_highdef": ahead,
            "dirty_count": len(dirty_lines),
            "last_commit": last_commit,
            "staging": staging,
            "expected_port": EXPECTED_PORT_HINTS.get(wt_path.name),
            "live": live,
        })

    # 4. Read global completion metrics from docs/hd-inventory.json
    inv_summary: dict = {}
    inv_path = ROOT / "docs" / "hd-inventory.json"
    if inv_path.is_file():
        try:
            inv = json.loads(inv_path.read_text(encoding="utf-8"))
            s_core = inv.get("summary", {}).get("core_graphical", {})
            s_all = inv.get("summary", {}).get("all_graphical_with_params", {})
            if s_core:
                inv_summary["core_pct"] = s_core.get("completion_pct", 0.0)
                inv_summary["core_done"] = s_core.get("complete_4x_32bpp", 0)
                inv_summary["core_total"] = s_core.get("total_sprites", 0)
            if s_all:
                inv_summary["full_pct"] = s_all.get("completion_pct", 0.0)
        except Exception:
            pass

    return {
        "inventory": inv_summary,
        "worktrees": worktrees_out,
    }


def build_server_meta(catalog: SpriteCatalog, own_port: int) -> dict:
    _, branch = _git_run(ROOT, ["rev-parse", "--abbrev-ref", "HEAD"])
    changed_blocks = 0
    changed_approved = 0
    changed_rejected = 0
    changed_pending = 0
    changed_rereview = 0
    rereview_mtime_max = 0.0
    rereview_blocks: List[str] = []
    for uid in catalog.ordered_uids:
        it = catalog.items[uid]
        if not catalog.to_look_at(uid):
            continue
        changed_blocks += 1
        rev, changed_since = catalog.review_of(uid)
        st = rev.get("status", "pending")
        if changed_since:
            changed_rereview += 1
            rereview_blocks.append(it["block_id"])
            _, modified = _files_newer_than(ROOT, [it["hd_png"], it["hd_mask_png"]], 1.0)
            rereview_mtime_max = max(rereview_mtime_max, modified)
        if st == "approved":
            changed_approved += 1
        elif st == "rejected":
            changed_rejected += 1
        else:
            changed_pending += 1
    return {
        "root": str(ROOT).replace("\\", "/"),
        "name": ROOT.name,
        "branch": branch,
        "port": own_port,
        "total_blocks": len(catalog.ordered_uids),
        "changed_blocks": changed_blocks,
        "changed_approved": changed_approved,
        "changed_rejected": changed_rejected,
        "changed_pending": changed_pending,
        "changed_rereview": changed_rereview,
        "rereview_mtime_max": rereview_mtime_max,
        "rereview_blocks": rereview_blocks,
    }


def list_ingame_runs() -> List[dict]:
    """Every series of in-game pictures, newest first."""
    runs = []
    for folder in INGAME_DIR.iterdir() if INGAME_DIR.is_dir() else []:
        pictures = [
            {
                "file": picture.name,
                "version": picture.stat().st_mtime_ns,
                "reference": (folder / "reference" / picture.name).is_file(),
            }
            for picture in sorted(folder.glob("*.png"))
            if not picture.stem.endswith("-compared")
        ]
        if not pictures:
            continue
        try:
            info = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
        modified = max(picture["version"] for picture in pictures) / 1e9
        runs.append({"name": folder.name, "modified": modified, "info": info, "pictures": pictures})
    return sorted(runs, key=lambda run: run["modified"], reverse=True)


def ingame_picture_path(run: str, file: str, reference: bool) -> Path:
    """Path of a picture; names that could lead out of the folder are refused."""
    if not re.fullmatch(r"\w[\w.-]*", run) or not re.fullmatch(r"\w[\w.-]*\.png", file):
        raise FileNotFoundError("No such picture")
    path = INGAME_DIR / run / ("reference" if reference else "") / file
    if not path.is_file():
        raise FileNotFoundError("No such picture")
    return path


@functools.lru_cache(maxsize=256)
def ingame_thumbnail(path: Path, modified: int) -> bytes:
    """The middle of a picture as a small JPEG; `modified` renews the cache when the picture changes."""
    with Image.open(path) as picture:
        width, height = picture.size
        middle = picture.convert("RGB").crop((width // 5, height // 5, width * 4 // 5, height * 4 // 5))
    middle.thumbnail((480, 480))
    buffer = io.BytesIO()
    middle.save(buffer, "JPEG", quality=82)
    return buffer.getvalue()


REVIEW_STATUSES = {"pending", "approved", "rejected"}
REVIEW_TAGS = {"recolour", "animation", "alignment", "halo", "style", "placeholder"}  # same as REASONS in review_ui.html
MAX_NOTE_LENGTH = 2000
MAX_BODY_SIZE = 64 * 1024


def is_own_host(host: str) -> bool:
    """Whether a Host header names this computer. Refusing other names stops web sites that point their domain at it."""
    try:
        name = (urllib.parse.urlsplit(f"//{host}").hostname or "").lower()
    except ValueError:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    computer, _, domain = name.partition(".")
    return name == "localhost" or (
        computer == socket.gethostname().lower() and (domain in ("", "local", "lan", "home") or domain.endswith(".ts.net"))
    )


def checked_review(body: Any, catalog: SpriteCatalog) -> Tuple[str, dict]:
    """The block and the review of a request; ValueError if anything in it is not what the page sends."""
    if not isinstance(body, dict) or body.get("uid") not in catalog.items:
        raise ValueError("Unknown block")
    status, tags, note, sprite_index = body.get("status"), body.get("tags", []), body.get("note", ""), body.get("sprite_idx")
    if status not in REVIEW_STATUSES:
        raise ValueError("Unknown status")
    if not isinstance(tags, list) or not all(isinstance(tag, str) and tag in REVIEW_TAGS for tag in tags):
        raise ValueError("Unknown tag")
    if not isinstance(note, str) or len(note) > MAX_NOTE_LENGTH:
        raise ValueError(f"The note must be a text of at most {MAX_NOTE_LENGTH} characters")
    note.encode("utf-8")  # half of a surrogate pair cannot be saved: UnicodeEncodeError is a ValueError
    if sprite_index is not None and type(sprite_index) is not int:
        raise ValueError("The sprite must be a number")
    # The page sends the fingerprint of what it showed: if the files changed meanwhile, the review is for the old picture.
    image = body.get("image") or catalog.image_of(body["uid"])
    if not isinstance(image, str) or not re.fullmatch(r"[0-9a-f]{16}", image):
        raise ValueError("Unknown image")
    return body["uid"], {"status": status, "tags": tags, "note": note, "sprite_idx": sprite_index, "image": image}


def remember_for_exams(catalog: SpriteCatalog, uid: str, review: dict) -> None:
    """Keep the pixels of a rejected block for the exams of the QA agent. A review counts even if this fails."""
    try:
        from ai_pipeline import qa
        qa.remember_review(catalog, uid, review)
    except Exception as error:
        print(f"[review] {uid} not kept as a case for qa.py: {error}", flush=True)


def make_handler(catalog: SpriteCatalog, own_port: int = 8765):
    class ReviewHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            # Concise server logs
            pass

        def _send_json(self, data: Any, status: int = 200) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_bytes(self, content: bytes, content_type: str, cache: str = "no-store") -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(content)

        def _send_html(self, html_bytes: bytes) -> None:
            self._send_bytes(html_bytes, "text/html; charset=utf-8")

        def _send_ingame_picture(self, query: Dict[str, List[str]]) -> None:
            def value(name: str) -> str:
                return query.get(name, [""])[0]

            try:
                path = ingame_picture_path(value("run"), value("file"), value("reference") == "1")
            except FileNotFoundError as error:
                self._send_json({"error": str(error)}, status=404)
                return
            # The page puts the version of the picture in the address, so the browser can keep it.
            cache = "private, max-age=604800"
            if value("small") == "1":
                self._send_bytes(ingame_thumbnail(path, path.stat().st_mtime_ns), "image/jpeg", cache)
            else:
                self._send_bytes(path.read_bytes(), "image/png", cache)

        def _refused(self) -> bool:
            """Answer 403 to requests that do not come from our own page."""
            host = self.headers.get("Host", "")
            origin = self.headers.get("Origin")
            allowed = is_own_host(host)
            if self.command == "POST":
                # A form of another site cannot send JSON, and a browser always names the origin of a POST.
                allowed = allowed and self.headers.get_content_type() == "application/json" and origin in (None, f"http://{host}", f"https://{host}")
            if not allowed:
                self.close_connection = True
                self._send_json({"error": "Request refused"}, status=403)
            return not allowed

        def do_GET(self) -> None:
            if self._refused():
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            try:
                if path == "/" or path == "/index.html":
                    self._send_html(UI_HTML_PATH.read_bytes())
                elif path == "/hub" or path == "/hub/":
                    self._send_html(HUB_HTML_PATH.read_bytes())
                elif path == "/ingame" or path == "/ingame/":
                    self._send_html(INGAME_HTML_PATH.read_bytes())
                elif path == "/review.css":
                    self._send_bytes(CSS_PATH.read_bytes(), "text/css; charset=utf-8")
                elif path == "/api/ingame":
                    self._send_json({"runs": list_ingame_runs()})
                elif path == "/api/ingame/picture":
                    self._send_ingame_picture(qs)
                elif path == "/api/meta":
                    self._send_json(build_server_meta(catalog, own_port))
                elif path == "/api/hub":
                    self._send_json(build_hub_status(catalog, own_port))
                elif path == "/api/palette":
                    self._send_json(catalog.palette_meta)
                elif path == "/api/catalog":
                    self._send_json(catalog.get_catalog_summary())
                elif path == "/api/sprite":
                    uid = qs.get("uid", [""])[0]
                    idx = int(qs.get("idx", ["0"])[0])
                    self._send_json(catalog.get_sprite_payload(uid, idx))
                elif path == "/api/measures":
                    self._send_json({"done": catalog.measures_done, "blocks": dict(catalog.measures)})
                elif path == "/api/reviews":
                    self._send_json(catalog.reviews)
                else:
                    self._send_json({"error": "Not found"}, status=404)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)

        def do_POST(self) -> None:
            if self._refused():
                return
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/api/reload":
                try:
                    catalog.img_cache.clear()
                    catalog.index_all()
                    catalog.measures_done = False
                    threading.Thread(target=catalog.measure_all, daemon=True).start()
                    self._send_json({"ok": True, "total_blocks": len(catalog.ordered_uids)})
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=500)
                return
            if parsed.path == "/api/submit_review":
                try:
                    _, branch = _git_run(ROOT, ["rev-parse", "--abbrev-ref", "HEAD"])
                    blocks_payload = []
                    for uid in catalog.ordered_uids:
                        it = catalog.items[uid]
                        if not catalog.to_look_at(uid):
                            continue
                        rev, _ = catalog.review_of(uid)
                        blocks_payload.append({
                            "uid": uid,
                            "block_id": it["block_id"],
                            "source_file": it["source_file"],
                            "category": it["category"],
                            "status": rev.get("status", "pending"),
                            "tags": rev.get("tags", []),
                            "note": rev.get("note", ""),
                            "sprite_idx": rev.get("sprite_idx"),
                            "updated_at": rev.get("updated_at"),
                        })
                    sig_path = ROOT / "ai_pipeline" / "tmp" / "review_signal.json"
                    payload = {
                        "submitted_at": datetime.now(timezone.utc).isoformat(),
                        "root": str(ROOT).replace("\\", "/"),
                        "branch": branch,
                        "port": own_port,
                        "approved": sum(1 for b in blocks_payload if b["status"] == "approved"),
                        "rejected": sum(1 for b in blocks_payload if b["status"] == "rejected"),
                        "pending": sum(1 for b in blocks_payload if b["status"] not in ("approved", "rejected")),
                        "blocks": blocks_payload,
                    }
                    write_json(sig_path, payload)
                    self._send_json({"ok": True, "signal": payload})
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=500)
                return
            if parsed.path != "/api/review":
                self._send_json({"error": "Not found"}, status=404)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_BODY_SIZE:
                    raise ValueError("Empty or too large request")
                uid, review = checked_review(json.loads(self.rfile.read(length).decode("utf-8")), catalog)
                catalog.record_decision(uid, review)
                remember_for_exams(catalog, uid, review)
                self._send_json({"ok": True, "review": catalog.review_of(uid)[0], "needs_rereview": catalog.review_of(uid)[1]})
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=400)

    return ReviewHandler


def get_lan_ips() -> List[str]:
    ips: List[str] = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips


def send_discord_webhook(webhook_url: str, title: str, description: str, color: int = 0x3B82F6, fields: Optional[List[dict]] = None) -> bool:
    """Send a rich embed notification to a Discord webhook (custom User-Agent required by Cloudflare)."""
    embed: Dict[str, Any] = {
        "title": title,
        "description": description,
        "color": color,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if fields:
        embed["fields"] = fields
    payload = json.dumps({"username": "OpenGFX2 HD Hub", "embeds": [embed]}).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "OpenGFX2-HD-Hub/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 200 <= resp.status < 300
    except Exception as exc:
        print(f"[hub-notify] Discord webhook error: {exc}", flush=True)
        return False


def load_hub_notify_config(cli_webhook: str = "") -> dict:
    cfg: dict = {
        "discord_webhook": "",
        "poll_seconds": 15.0,
        "lan_host": "192.168.100.103",
        "tailscale_host": "100.108.211.103",
    }
    cfg_path = ROOT / "ai_pipeline" / "tmp" / "hub_notify.json"
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass
    env_url = os.environ.get("OPENGFX2_DISCORD_WEBHOOK", "").strip()
    if env_url:
        cfg["discord_webhook"] = env_url
    if cli_webhook:
        cfg["discord_webhook"] = cli_webhook.strip()
    return cfg


def start_hub_notifier_thread(catalog: SpriteCatalog, own_port: int, cfg: dict, send_test: bool = False) -> Optional[threading.Thread]:
    webhook = (cfg.get("discord_webhook") or "").strip()
    if not webhook:
        return None
    poll_sec = max(5.0, float(cfg.get("poll_seconds", 15.0)))
    lan_host = cfg.get("lan_host") or "192.168.100.103"
    ts_host = cfg.get("tailscale_host") or "100.108.211.103"

    def _format_links(port: int) -> str:
        return (
            f"[LAN :{port}](http://{lan_host}:{port}/) · "
            f"[Tailscale :{port}](http://{ts_host}:{port}/) · "
            f"[Hub](http://{lan_host}:{own_port}/hub)"
        )

    def _worker() -> None:
        # Seed baseline state from current hub snapshot so restarting doesn't re-spam old batches
        prev_pending: Dict[str, int] = {}
        prev_blocks: Dict[str, int] = {}
        prev_rereview: Dict[str, int] = {}
        prev_rereview_mtime: Dict[str, float] = {}
        try:
            snap = build_hub_status(catalog, own_port)
            active_lines = []
            for w in snap.get("worktrees", []):
                if w.get("is_main"):
                    continue
                live = w.get("live")
                pend = int(live.get("changed_pending", 0)) if live else 0
                tot = int(live.get("changed_blocks", 0)) if live else 0
                rr = int(live.get("changed_rereview", 0)) if live else 0
                rr_m = float(live.get("rereview_mtime_max", 0.0)) if live else 0.0
                prev_pending[w["name"]] = pend
                prev_blocks[w["name"]] = tot
                prev_rereview[w["name"]] = rr
                prev_rereview_mtime[w["name"]] = rr_m
                if live and (pend > 0 or rr > 0):
                    parts = []
                    if pend > 0:
                        parts.append(f"**{pend}** à valider")
                    if rr > 0:
                        parts.append(f"**{rr}** corrigé(s) à revérifier")
                    active_lines.append(f"• **{w.get('label', w['name'])}** : {' · '.join(parts)} — {_format_links(live['port'])}")
            if send_test:
                desc = (
                    "Le Hub surveille tes worktrees toutes les "
                    f"{int(poll_sec)} s et te préviendra dès qu'un nouveau lot ou une correction sera prêt(e).\n\n"
                )
                if active_lines:
                    desc += "**En attente actuellement :**\n" + "\n".join(active_lines)
                else:
                    desc += "Aucun lot en attente pour le moment."
                ok = send_discord_webhook(
                    webhook,
                    title="🟢 OpenGFX2 HD Hub — Notifications Discord activées",
                    description=desc,
                    color=0x22C55E,
                )
                print(f"[hub-notify] Startup test notification sent: ok={ok}", flush=True)
        except Exception as exc:
            print(f"[hub-notify] Baseline init warning: {exc}", flush=True)

        while True:
            time.sleep(poll_sec)
            try:
                snap = build_hub_status(catalog, own_port)
                for w in snap.get("worktrees", []):
                    if w.get("is_main"):
                        continue
                    name = w["name"]
                    live = w.get("live")
                    pend = int(live.get("changed_pending", 0)) if live else 0
                    tot = int(live.get("changed_blocks", 0)) if live else 0
                    rr = int(live.get("changed_rereview", 0)) if live else 0
                    rr_m = float(live.get("rereview_mtime_max", 0.0)) if live else 0.0
                    old_pend = prev_pending.get(name, 0)
                    old_tot = prev_blocks.get(name, 0)
                    old_rr = prev_rereview.get(name, 0)
                    old_rr_m = prev_rereview_mtime.get(name, 0.0)

                    # 1) New pending blocks appeared
                    notify_new = bool(live) and pend > 0 and (
                        (old_pend == 0)
                        or (pend > old_pend)
                        or (tot > old_tot)
                    )
                    # 2) Rejected blocks were modified/rebuilt on disk since user rejected them
                    notify_fix = bool(live) and rr > 0 and (
                        (rr > old_rr)
                        or (rr_m > old_rr_m + 1.0)
                    )

                    if live and (notify_new or notify_fix):
                        port = int(live["port"])
                        ok_cnt = int(live.get("changed_approved", 0))
                        bad_cnt = int(live.get("changed_rejected", 0))
                        commit_str = w.get("last_commit") or "—"
                        if notify_fix and not notify_new:
                            rr_ids = live.get("rereview_blocks") or []
                            ids_str = f" (`{', '.join(rr_ids[:8])}`)" if rr_ids else ""
                            title = f"🔄 Corrections prêtes à revérifier — {w.get('label', name)}"
                            desc = (
                                f"**{rr} bloc(s) rejeté(s) corrigé(s)**{ids_str} sur `{w.get('branch', '?')}` "
                                f"(✓ {ok_cnt} · ✕ {bad_cnt} · ⏳ {pend})\n"
                                f"{_format_links(port)}\n"
                                f"Dernier commit : `{commit_str}`"
                            )
                            color = 0xF59E0B
                        else:
                            title = f"🎨 Lot prêt à vérifier — {w.get('label', name)}"
                            extra_rr = f" · 🔄 {rr} corrigé(s)" if rr > 0 else ""
                            desc = (
                                f"**{pend} bloc(s) à valider**{extra_rr} sur `{w.get('branch', '?')}` "
                                f"(total modifiés : {tot} · ✓ {ok_cnt} · ✕ {bad_cnt})\n"
                                f"{_format_links(port)}\n"
                                f"Dernier commit : `{commit_str}`"
                            )
                            color = 0x3B82F6
                        sent = send_discord_webhook(webhook, title=title, description=desc, color=color)
                        print(f"[hub-notify] Notified Discord for {name} (pending={pend}, rereview={rr}, port={port}, ok={sent})", flush=True)

                    prev_pending[name] = pend
                    prev_blocks[name] = tot
                    prev_rereview[name] = rr
                    prev_rereview_mtime[name] = rr_m
            except Exception as exc:
                print(f"[hub-notify] Poll error: {exc}", flush=True)

    t = threading.Thread(target=_worker, name="hub-discord-notifier", daemon=True)
    t.start()
    print(f"[hub-notify] Discord watcher active (every {int(poll_sec)}s)", flush=True)
    return t


def main() -> None:
    parser = argparse.ArgumentParser(description="OpenGFX2 Mobile HD Sprite Review Server")
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8765, help="Port (default: 8765)")
    parser.add_argument(
        "--reviews-file",
        default="ai_pipeline/reviews.json",
        help="Path to persistent review JSON (default: ai_pipeline/reviews.json)",
    )
    parser.add_argument(
        "--discord-webhook",
        default="",
        help="Optional Discord webhook URL for Hub pending-batch notifications (or set ai_pipeline/tmp/hub_notify.json)",
    )
    parser.add_argument(
        "--notify-test",
        action="store_true",
        help="Send a startup summary notification to Discord on launch",
    )
    args = parser.parse_args()

    reviews_path = (ROOT / args.reviews_file).resolve()
    print("[review] Indexing OpenGFX2 HD sprite blocks...", flush=True)
    catalog = SpriteCatalog(reviews_path)
    changed_cnt = sum(1 for u in catalog.ordered_uids if catalog.items[u]["changed_in_branch"])
    print(
        f"[review] Indexed {len(catalog.ordered_uids)} HD blocks "
        f"({changed_cnt} in modified branch files). Reviews: {reviews_path}",
        flush=True,
    )

    if args.port == 8765 or args.discord_webhook or args.notify_test:
        notify_cfg = load_hub_notify_config(args.discord_webhook)
        start_hub_notifier_thread(catalog, args.port, notify_cfg, send_test=args.notify_test)

    threading.Thread(target=catalog.measure_all, daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(catalog, own_port=args.port))
    print(f"[review] Server listening on http://localhost:{args.port} (Hub: http://localhost:{args.port}/hub)", flush=True)
    for ip in get_lan_ips():
        print(f"[review] LAN URL: http://{ip}:{args.port} | Hub: http://{ip}:{args.port}/hub", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[review] Shutting down.", flush=True)
        server.server_close()


if __name__ == "__main__":
    main()
