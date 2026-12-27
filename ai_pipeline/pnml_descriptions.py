#!/usr/bin/env python3
"""
Reusable PNML sprite description extractor for OpenGFX2 High Def.

Extracts human-readable descriptions (inline `//` comments + section header comments)
for every sprite block in `baseset/nml/**/*.pnml` and maps exact 1x sprite bounding boxes
to their `(block_id, description)` so both the mobile QA tool and AI generation prompts
automatically know what each sprite represents.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
BASESET_DIR = ROOT / "baseset"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai_pipeline.inventory_hd import (  # noqa: E402
    BASESET_PNMLS,
    extract_balanced_block,
    preprocess_32ez_lines,
    strip_comments,
)


def _clean_comment(raw: str) -> str:
    s = raw.lstrip("/").strip()
    s = re.sub(r"^\d+(?:\s*[-–]\s*\d+)?\s*[:\-]?\s*", "", s).strip()
    return s


def _normalize_sheet_stem(rel_path: str) -> str:
    p = rel_path.replace("\\", "/")
    p = re.sub(r"_(8bpp|32bpp|bt32bpp|rm32bpp)\.png$", "", p, flags=re.IGNORECASE)
    return p.lower()


def _resolve_from_baseset(png_from_baseset: str) -> str:
    if not png_from_baseset:
        return ""
    p = (BASESET_DIR / png_from_baseset).resolve()
    try:
        return p.relative_to(ROOT).as_posix()
    except ValueError:
        return str(p).replace("\\", "/")


def _extract_desc_from_lines(lines_only: List[str], sources_by_line: List[str], line_idx: int, src_file: str, base_png: str) -> str:
    raw_line = lines_only[line_idx] if 0 <= line_idx < len(lines_only) else ""
    inline = ""
    if "//" in raw_line:
        after = raw_line.split("//", 1)[1].strip()
        if after and not after.startswith(("#", "alternative_sprites", "base_graphics", "template_")):
            inline = _clean_comment(after)

    direct_prev = ""
    j = line_idx - 1
    while j >= 0 and sources_by_line[j] == src_file:
        s = lines_only[j].strip()
        if not s:
            break
        if s.startswith("//"):
            cand = _clean_comment(s)
            if cand and not cand.startswith(("#", "alternative_sprites", "base_graphics", "template_")):
                direct_prev = cand
            break
        if s.startswith("#"):
            j -= 1
            continue
        break

    section = ""
    k = line_idx - 1
    while k >= 0 and sources_by_line[k] == src_file and (line_idx - k) <= 80:
        s = lines_only[k].strip()
        if s.startswith("//"):
            is_header = k == 0 or sources_by_line[k - 1] != src_file or not lines_only[k - 1].strip()
            if is_header:
                cand = _clean_comment(s)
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


def lookup_sheet_sprite_descriptions(sheet_1x_rel: str) -> List[dict]:
    """Return all NML 1x sprite entries for a given 1x spritesheet with exact boxes & descriptions.

    Each returned item contains:
      {"block_id": str, "source_file": str, "description": str, "view_idx": int,
       "bbox_1x": [x0, y0, x1, y1]}
    """
    # Lazy import to avoid circular dependency if called from review_server
    from ai_pipeline.review_server import expand_nml_sprites

    target_norm = _normalize_sheet_stem(sheet_1x_rel)
    block_pattern = re.compile(
        r"\b(base_graphics|replacenew|replace|spriteset)\b"
        r"(?:\s+([A-Za-z_][A-Za-z0-9_]*))?\s*\(([^)]*)\)\s*\{"
    )

    entries: List[dict] = []
    for _, pnml_path in BASESET_PNMLS:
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

        templates: Dict[str, Tuple[List[str], str]] = {}
        for tm in re.finditer(r"\btemplate\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)\s*\{", full_text):
            tname = tm.group(1)
            params = [p.strip() for p in tm.group(2).split(",") if p.strip()]
            tbody, _ = extract_balanced_block(full_text, tm.end() - 1)
            templates[tname] = (params, tbody)

        for m in block_pattern.finditer(full_text):
            kind = m.group(1)
            explicit_name = m.group(2)
            args_str = m.group(3)
            quoted = re.findall(r'"([^"]*)"', args_str)
            if not quoted:
                continue
            base_png = _resolve_from_baseset(quoted[0])
            if _normalize_sheet_stem(base_png) != target_norm:
                continue

            body, _ = extract_balanced_block(full_text, m.end() - 1)
            blk_line_idx = line_index_at(m.start())
            src_file = sources_by_line[blk_line_idx]
            args_parts = [p.strip() for p in args_str.split(",")]
            block_id = (explicit_name or (args_parts[0] if args_parts else "unnamed")) if kind == "spriteset" else (explicit_name or "unnamed")
            desc = _extract_desc_from_lines(lines_only, sources_by_line, blk_line_idx, src_file, base_png)
            boxes = expand_nml_sprites(body, templates)
            for v_idx, b in enumerate(boxes):
                if b.get("png") and _normalize_sheet_stem(_resolve_from_baseset(b["png"])) != target_norm:
                    continue
                entries.append({
                    "block_id": block_id,
                    "source_file": src_file,
                    "description": desc,
                    "view_idx": v_idx,
                    "bbox_1x": [int(b["x"]), int(b["y"]), int(b["x"] + b["w"]), int(b["y"] + b["h"])],
                })
    return entries


def match_box_to_pnml(bbox_1x: Tuple[int, int, int, int], entries: List[dict]) -> Optional[dict]:
    """Match a `find_sprites()` 1x bbox to its NML block entry via max intersection / center containment."""
    x0, y0, x1, y1 = bbox_1x
    cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
    best: Optional[dict] = None
    best_score = 0.0
    for e in entries:
        ex0, ey0, ex1, ey1 = e["bbox_1x"]
        ix = max(0, min(x1, ex1) - max(x0, ex0))
        iy = max(0, min(y1, ey1) - max(y0, ey0))
        inter = ix * iy
        if inter > best_score:
            best_score = float(inter)
            best = e
        elif best is None and ex0 <= cx <= ex1 and ey0 <= cy <= ey1:
            best = e
    return best
