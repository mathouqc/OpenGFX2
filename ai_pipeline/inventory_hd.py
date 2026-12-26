#!/usr/bin/env python3
"""
Automated HD (32bpp 4x zoom) sprite inventory and completion analyzer for OpenGFX2.

Parses all 6 baseset PNML compilation units (following #include directives and
applying the exact 32ez preprocessor rules from templates/nml_preprocessor.py),
recursively expands NML templates to count exact individual sprites, and reports:
  - True 32bpp 4x (ZOOM_LEVEL_IN_4X + BIT_DEPTH_32BPP) completion
  - Partial HD states (4x 8bpp only, 1x 32bpp only, 2x GUI only, 1x 8bpp only)
  - Breakdown by logical category, by GRF, and by source PNML file
  - Separation between core sprites, parameter-switchable variants, fonts,
    recolour tables, and empty placeholders
  - Deduplicated list of unique 1x sprite sheets missing 4x (256/ or 4/) sources
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
BASESET_DIR = ROOT / "baseset"

BASESET_PNMLS = [
    ("ogfx21_base", BASESET_DIR / "ogfx21_base.pnml"),
    ("ogfx2c_arctic", BASESET_DIR / "ogfx2c_arctic.pnml"),
    ("ogfx2h_tropical", BASESET_DIR / "ogfx2h_tropical.pnml"),
    ("ogfx2t_toyland", BASESET_DIR / "ogfx2t_toyland.pnml"),
    ("ogfx2i_logos", BASESET_DIR / "ogfx2i_logos.pnml"),
    ("ogfx2e_extra", BASESET_DIR / "ogfx2e_extra.pnml"),
]


@dataclass
class SpriteBlock:
    grf: str
    source_file: str
    kind: str  # base_graphics, replace, replacenew, spriteset, font_glyph
    block_id: str
    base_png: str
    category: str
    is_param_variant: bool
    is_font: bool
    sprite_count: int = 0
    empty_count: int = 0
    recolour_count: int = 0
    alts: List[dict] = field(default_factory=list)

    @property
    def is_graphical(self) -> bool:
        return self.sprite_count > 0 and not self.is_font

    def has_alt(self, zoom: str, depth: str) -> bool:
        return any(a["zoom"] == zoom and a["depth"] == depth for a in self.alts)

    @property
    def has_4x_32bpp(self) -> bool:
        return self.has_alt("ZOOM_LEVEL_IN_4X", "BIT_DEPTH_32BPP")

    @property
    def has_4x_8bpp(self) -> bool:
        return self.has_alt("ZOOM_LEVEL_IN_4X", "BIT_DEPTH_8BPP")

    @property
    def has_1x_32bpp(self) -> bool:
        return self.has_alt("ZOOM_LEVEL_NORMAL", "BIT_DEPTH_32BPP")

    @property
    def has_2x_any(self) -> bool:
        return any(a["zoom"] == "ZOOM_LEVEL_IN_2X" for a in self.alts)

    @property
    def status(self) -> str:
        if self.has_4x_32bpp:
            return "complete_4x_32bpp"
        if self.has_4x_8bpp:
            return "partial_4x_8bpp_only"
        if self.has_1x_32bpp:
            return "partial_1x_32bpp_only"
        if self.has_2x_any:
            return "partial_2x_only"
        return "missing_1x_8bpp_only"


def strip_comments(text: str) -> str:
    """Remove /* ... */ and // ... comments while preserving line count."""
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    return text


def preprocess_32ez_lines(pnml_path: Path) -> List[Tuple[str, str]]:
    """
    Expand #include lines one level (matching templates/nml_preprocessor.py)
    and strip #ez and #32 markers for 32ez target.
    Returns list of (source_rel_path, line).
    """
    base_dir = pnml_path.parent
    result: List[Tuple[str, str]] = []
    rel_main = pnml_path.relative_to(ROOT).as_posix()

    def clean_line(line: str) -> str:
        return line.replace("#ez ", "").replace("#32 ", "")

    for raw in pnml_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if raw.startswith("#include"):
            inc_rel = raw[len("#include") + 2 : -1]
            inc_path = (base_dir / inc_rel).resolve()
            if inc_path.is_file():
                src_label = inc_path.relative_to(ROOT).as_posix()
                for inc_line in inc_path.read_text(encoding="utf-8", errors="replace").splitlines():
                    result.append((src_label, clean_line(inc_line)))
            else:
                result.append((rel_main, f"// MISSING INCLUDE: {inc_rel}"))
        else:
            result.append((rel_main, clean_line(raw)))
    return result


def classify_block(source_file: str, base_png: str, kind: str) -> Tuple[str, bool, bool]:
    """Return (category, is_param_variant, is_font)."""
    sf = source_file.lower()
    png = base_png.lower()

    if kind == "font_glyph" or "font" in sf or "/fonts/" in png:
        return ("Fonts (TTF Generated)", False, True)

    is_param = "extra-param-" in sf

    if is_param:
        if "terrain" in sf:
            return ("Param Variants - Terrain & Infra", True, False)
        if "trees" in sf:
            return ("Param Variants - Trees", True, False)
        if "foundations" in sf:
            return ("Param Variants - Foundations", True, False)
        if "cursors" in sf:
            return ("Param Variants - Cursors", True, False)
        if "logos" in sf:
            return ("Param Variants - Logos", True, False)
        return ("Param Variants - Other", True, False)

    # Check by source file name and sprite path
    if "faces" in sf or "face" in png:
        return ("Company Faces", False, False)
    if "logos-" in sf or "title_letters" in png or "highscore" in png or "newspaper" in png or "tycoon" in png:
        return ("Logos & Screens", False, False)
    if "cursor" in sf or "/cursors/" in png:
        return ("GUI - Cursors", False, False)
    if "selector" in png or "terraform" in sf or "autorail" in sf:
        return ("GUI - Selectors", False, False)
    if "gui" in sf or "flags" in sf or "airport-preview" in sf or "/icons/" in png:
        # Note: extra-openttd-gui.pnml contains a few real world sprites (e.g., rail waypoint, bridge piers, heliport tile)
        if "/stations/" in png:
            return ("Stations, Depots & Airports", False, False)
        if "/bridges/" in png:
            return ("Bridges & Aqueducts", False, False)
        if "/infrastructure/" in png and "airport" in png:
            return ("Stations, Depots & Airports", False, False)
        if "/trees/" in png:
            return ("Trees", False, False)
        return ("GUI - Icons & Elements", False, False)

    if "aircraft" in sf or "air_" in png or "/aircraft" in png:
        return ("Vehicles - Aircraft", False, False)
    if "ships" in sf or "water_32bpp" in png or "water_8bpp" in png or "water_toyland" in png:
        if "/vehicles/" in png or "ships" in sf:
            return ("Vehicles - Ships", False, False)
    if "road-vehicles" in sf or "/vehicles/" in png and ("road_" in png or "tram_" in png):
        return ("Vehicles - Road", False, False)
    if (
        "rail-vehicles" in sf
        or "paxwagon" in sf
        or "pass-waggon" in sf
        or "maglev" in sf and "/vehicles/" in png
        or "/vehicles/" in png and ("rail_" in png or "monorail" in png or "maglev" in png or "monolev" in png)
    ):
        return ("Vehicles - Rail", False, False)
    if "effect" in sf or "smoke" in sf or "powernaut-steam" in sf or "/effects/" in png:
        return ("Effects & Animations", False, False)
    if "hq" in sf or "objects" in sf or "statue" in sf:
        return ("Objects & Company HQ", False, False)
    if "houses" in sf or "/towns/" in png:
        if "streetfurniture" in png:
            return ("Road & Tram Infrastructure", False, False)
        return ("Towns & Houses", False, False)
    if "industries" in sf or "oil-well" in sf or "forest" in sf or "candy-forest" in sf or "/industries/" in png:
        return ("Industries", False, False)
    if "farm" in sf:
        return ("Terrain - Farm Fields", False, False)
    if "trees" in sf or "/trees/" in png:
        return ("Trees", False, False)
    if "bridges" in sf or "aqueduct" in sf or "bridge-decks" in sf or "/bridges/" in png:
        return ("Bridges & Aqueducts", False, False)
    if "tunnel" in sf:
        return ("Tunnels", False, False)
    if (
        "airports" in sf
        or "roadstops" in sf
        or "docks" in sf
        or "locks" in sf
        or "stations" in sf
        or "road-depot" in sf
        or "road-stops" in sf
        or "road-waypoints" in sf
        or "bus-truck-stop" in sf
        or "/stations/" in png
    ):
        return ("Stations, Depots & Airports", False, False)
    if "signals" in sf or "/signals/" in png:
        return ("Signals", False, False)
    if "foundation" in sf or "/foundations/" in png:
        return ("Foundations", False, False)
    if "water" in sf or "shores" in sf or "canals" in sf or "rivers" in sf:
        return ("Water, Coasts & Canals", False, False)
    if "road" in sf or "tram" in sf or "oneway" in sf:
        return ("Road & Tram Infrastructure", False, False)
    if "rail" in sf or "maglev" in sf or "monorail" in sf or "erails" in sf or "sloped-tracks" in sf or "level-crossings" in sf:
        return ("Rail Infrastructure", False, False)
    if "terrain" in sf or "bare-land" in sf or "rough-land" in sf or "overlay-rocks" in sf or "/terrain/" in png:
        return ("Terrain & Ground", False, False)
    if "infrastructure" in sf or "/infrastructure/" in png:
        return ("Rail & Road Infrastructure", False, False)
    return ("Other", False, False)


def extract_balanced_block(text: str, open_brace_idx: int) -> Tuple[str, int]:
    """Given index of '{', return (inner_text, close_brace_idx)."""
    depth = 0
    i = open_brace_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[open_brace_idx + 1 : i], i
        i += 1
    return text[open_brace_idx + 1 :], n - 1


def count_sprites_in_body(body: str, templates: Dict[str, str], depth: int = 0) -> Tuple[int, int, int]:
    """
    Recursively count (real_sprites, empty_sprites, recolour_sprites) in a block body.
    """
    if depth > 12:
        return (0, 0, 0)

    real_count = 0
    empty_count = 0
    recolour_count = 0

    # Remove recolour_sprite { ... } blocks and count them
    pos = 0
    cleaned_parts = []
    for m in re.finditer(r"\brecolour_sprite\s*\{", body):
        if m.start() < pos:
            continue
        cleaned_parts.append(body[pos : m.start()])
        _, end_idx = extract_balanced_block(body, m.end() - 1)
        recolour_count += 1
        pos = end_idx + 1
    cleaned_parts.append(body[pos:])
    rest = "".join(cleaned_parts)

    # Count direct [...] sprite definitions (excluding brackets inside strings)
    # Remove quoted strings first so brackets in filenames can't confuse matching
    rest_no_str = re.sub(r'"[^"]*"', '""', rest)
    direct_brackets = re.findall(r"\[[^\]]+\]", rest_no_str)
    real_count += len(direct_brackets)

    # Remove [...] before searching template invocations
    rest_no_brackets = re.sub(r"\[[^\]]+\]", " ", rest_no_str)

    # Match template calls: identifier(...)
    for m in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(", rest_no_brackets):
        name = m.group(1)
        if name == "template_empty":
            empty_count += 1
        elif name in templates:
            r, e, rc = count_sprites_in_body(templates[name], templates, depth + 1)
            real_count += r
            empty_count += e
            recolour_count += rc

    return (real_count, empty_count, recolour_count)


def parse_grf_pnml(grf_name: str, pnml_path: Path) -> List[SpriteBlock]:
    tagged_lines = preprocess_32ez_lines(pnml_path)

    # Build combined text + line->source mapping
    lines_only = [l for _, l in tagged_lines]
    sources_by_line = [s for s, _ in tagged_lines]
    full_text = strip_comments("\n".join(lines_only))

    # Build line start offsets for binary/linear lookup of source file
    line_starts = [0]
    for line in full_text.split("\n"):
        line_starts.append(line_starts[-1] + len(line) + 1)

    def source_at(char_idx: int) -> str:
        # Binary search
        lo, hi = 0, len(sources_by_line) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if line_starts[mid] <= char_idx < line_starts[mid + 1]:
                return sources_by_line[mid]
            elif char_idx < line_starts[mid]:
                hi = mid - 1
            else:
                lo = mid + 1
        return sources_by_line[-1]

    # Pass 1: Collect all templates
    templates: Dict[str, str] = {}
    for m in re.finditer(r"\btemplate\s+([A-Za-z_][A-Za-z0-9_]*)\s*\([^)]*\)\s*\{", full_text):
        tname = m.group(1)
        tbody, _ = extract_balanced_block(full_text, m.end() - 1)
        templates[tname] = tbody

    # Pass 2: Collect all sprite blocks and alternative_sprites in order
    # Patterns:
    #   base_graphics NAME(args) { ... }
    #   replace NAME(args) { ... }
    #   replacenew NAME(args) { ... }
    #   font_glyph NAME(args) { ... }
    #   spriteset (NAME, args) { ... }
    #   alternative_sprites (NAME, ZOOM, DEPTH, ...) { ... }
    block_pattern = re.compile(
        r"\b(base_graphics|replacenew|replace|font_glyph|spriteset|alternative_sprites)\b"
        r"(?:\s+([A-Za-z_][A-Za-z0-9_]*))?\s*\(([^)]*)\)\s*\{"
    )

    blocks_by_id: Dict[str, List[SpriteBlock]] = defaultdict(list)
    all_blocks: List[SpriteBlock] = []

    for m in block_pattern.finditer(full_text):
        kind = m.group(1)
        explicit_name = m.group(2)
        args_str = m.group(3)
        body, _ = extract_balanced_block(full_text, m.end() - 1)
        src_file = source_at(m.start())

        # Extract quoted strings from args
        quoted = re.findall(r'"([^"]*)"', args_str)
        args_parts = [p.strip() for p in args_str.split(",")]

        if kind == "alternative_sprites":
            target_id = args_parts[0] if args_parts else ""
            zoom = args_parts[1] if len(args_parts) > 1 else ""
            depth = args_parts[2] if len(args_parts) > 2 else ""
            png = quoted[0] if quoted else ""
            mask_png = quoted[1] if len(quoted) > 1 else ""
            alt_info = {
                "zoom": zoom,
                "depth": depth,
                "png": png,
                "mask_png": mask_png,
                "source_file": src_file,
            }
            # Attach to the most recently defined block with target_id (handles duplicate names in if/else blocks)
            if target_id in blocks_by_id:
                blocks_by_id[target_id][-1].alts.append(alt_info)
            continue

        if kind == "spriteset":
            block_id = explicit_name or (args_parts[0] if args_parts else "unnamed")
        else:
            block_id = explicit_name or "unnamed"

        base_png = quoted[0] if quoted else ""
        if not base_png:
            # Sometimes individual sprites specify filenames inside the body
            body_pngs = re.findall(r'"([^"]+\.png)"', body)
            if body_pngs:
                base_png = body_pngs[0]

        real_cnt, empty_cnt, recolour_cnt = count_sprites_in_body(body, templates)
        category, is_param, is_font = classify_block(src_file, base_png, kind)

        blk = SpriteBlock(
            grf=grf_name,
            source_file=src_file,
            kind=kind,
            block_id=block_id,
            base_png=base_png,
            category=category,
            is_param_variant=is_param,
            is_font=is_font,
            sprite_count=real_cnt,
            empty_count=empty_cnt,
            recolour_count=recolour_cnt,
        )
        blocks_by_id[block_id].append(blk)
        all_blocks.append(blk)

    return all_blocks


def summarize_blocks(blocks: List[SpriteBlock]) -> dict:
    total = sum(b.sprite_count for b in blocks)
    c_4x32 = sum(b.sprite_count for b in blocks if b.status == "complete_4x_32bpp")
    c_4x8 = sum(b.sprite_count for b in blocks if b.status == "partial_4x_8bpp_only")
    c_1x32 = sum(b.sprite_count for b in blocks if b.status == "partial_1x_32bpp_only")
    c_2x = sum(b.sprite_count for b in blocks if b.status == "partial_2x_only")
    c_1x8 = sum(b.sprite_count for b in blocks if b.status == "missing_1x_8bpp_only")
    missing_4x32 = total - c_4x32
    pct = (100.0 * c_4x32 / total) if total else 0.0
    any_4x = c_4x32 + c_4x8
    pct_any_4x = (100.0 * any_4x / total) if total else 0.0
    missing_any_4x = total - any_4x
    return {
        "blocks": len(blocks),
        "total_sprites": total,
        "complete_4x_32bpp": c_4x32,
        "missing_4x_32bpp": missing_4x32,
        "complete_4x_any": any_4x,
        "missing_any_4x": missing_any_4x,
        "partial_4x_8bpp_only": c_4x8,
        "partial_1x_32bpp_only": c_1x32,
        "partial_2x_only": c_2x,
        "missing_1x_8bpp_only": c_1x8,
        "completion_pct": round(pct, 2),
        "completion_any_4x_pct": round(pct_any_4x, 2),
    }


def collect_missing_sheets(blocks: List[SpriteBlock]) -> List[dict]:
    """Deduplicate missing 4x 32bpp work by 1x base sprite sheet path."""
    sheets: Dict[str, dict] = {}
    for b in blocks:
        if not b.is_graphical or b.has_4x_32bpp:
            continue
        key = b.base_png or f"<inline:{b.source_file}>"
        if key not in sheets:
            norm = key.replace("../", "")
            src_32 = norm.replace("_8bpp.png", "_32bpp.png")
            cand_4x = src_32.replace("/64/", "/256/").replace("/1/", "/4/")
            cand_4x_8bpp = norm.replace("/64/", "/256/").replace("/1/", "/4/")
            raw_dir_4x_exists = False
            if "/256/" in cand_4x or "/4/" in cand_4x:
                raw_check = ROOT / cand_4x.replace("/pygen/", "/")
                raw_shape = ROOT / cand_4x.replace("/pygen/", "/").replace("_32bpp.png", "_shape.png")
                raw_dir_4x_exists = (
                    raw_check.is_file()
                    or raw_shape.is_file()
                    or (ROOT / cand_4x).is_file()
                    or (ROOT / cand_4x_8bpp).is_file()
                    or b.has_4x_8bpp
                )
            sheets[key] = {
                "base_png": norm,
                "category": b.category,
                "missing_sprites": 0,
                "blocks": 0,
                "statuses": set(),
                "source_files": set(),
                "has_existing_4x_asset_hint": raw_dir_4x_exists,
            }
        sheets[key]["missing_sprites"] += b.sprite_count
        sheets[key]["blocks"] += 1
        sheets[key]["statuses"].add(b.status)
        sheets[key]["source_files"].add(b.source_file)
        if b.has_4x_8bpp:
            sheets[key]["has_existing_4x_asset_hint"] = True

    out = []
    for item in sheets.values():
        item["statuses"] = sorted(item["statuses"])
        item["source_files"] = sorted(item["source_files"])
        out.append(item)
    out.sort(key=lambda x: (-x["missing_sprites"], x["category"], x["base_png"]))
    return out


def render_markdown(report: dict) -> str:
    lines: List[str] = []
    lines.append("# HD Sprite Inventory (32bpp 4x Zoom) — OpenGFX2 High Def")
    lines.append("")
    lines.append(
        "> Automatically generated by [`ai_pipeline/inventory_hd.py`](../ai_pipeline/inventory_hd.py) "
        "from all 6 baseset GRFs (`ogfx21_base`, `ogfx2c_arctic`, `ogfx2h_tropical`, "
        "`ogfx2t_toyland`, `ogfx2i_logos`, `ogfx2e_extra`) with full NML template expansion."
    )
    lines.append("")

    core = report["summary"]["core_graphical"]
    world = report["summary"]["core_world_only"]
    all_g = report["summary"]["all_graphical_with_params"]
    non_g = report["summary"]["non_graphical_excluded"]

    lines.append("## 1. Actual Completion Percentage")
    lines.append("")
    lines.append("| Scope | Total Sprites | 32bpp 4x | 4x 8bpp Only (NML Wiring) | No 4x At All (Need Art) | 1x 32bpp Only | 2x GUI Only | 1x 8bpp Only | Strict 32bpp 4x % | Any 4x (8+32bpp) % |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")

    def row(label: str, s: dict) -> str:
        return (
            f"| **{label}** | {s['total_sprites']} | {s['complete_4x_32bpp']} | {s['partial_4x_8bpp_only']} | "
            f"{s['missing_any_4x']} | {s['partial_1x_32bpp_only']} | {s['partial_2x_only']} | "
            f"{s['missing_1x_8bpp_only']} | **{s['completion_pct']:.2f}%** | {s['completion_any_4x_pct']:.2f}% |"
        )

    lines.append(row("Core baseset (excl. param variants & fonts)", core))
    lines.append(row("Core 2D world (excl. GUI, cursors, faces & logos)", world))
    lines.append(row("Full baseset (incl. parameter variants)", all_g))
    lines.append("")
    lines.append(
        f"- **Non-graphical items excluded from denominator**: "
        f"{non_g['font_sprites']} font glyphs (vector-generated at 1x/2x/4x from OpenTTD-TTF), "
        f"{non_g['recolour_sprites']} `recolour_sprite` tables, "
        f"{non_g['empty_sprites']} `template_empty()` placeholder slots."
    )
    lines.append(
        f"- **Quick wins identified (4x 8bpp already present, 32bpp 4x not yet wired in NML)**: "
        f"**{core['partial_4x_8bpp_only']}** core sprites (**{all_g['partial_4x_8bpp_only']}** with parameter variants) "
        f"— mainly trees, bridges, gen-1 lorries, and rail wagons/engines already present in `256/`."
    )
    lines.append(
        f"- **Unique 1x spritesheets missing 32bpp 4x**: "
        f"**{report['summary']['unique_missing_sheets_core']}** core sheets "
        f"(of which **{report['summary']['unique_missing_sheets_core_need_art']}** require new 4x artwork)."
    )
    lines.append("")

    lines.append("## 2. Breakdown by Category (Core Baseset)")
    lines.append("")
    lines.append("| Category | Total | 32bpp 4x | Missing 32bpp 4x | 4x 8bpp Only | No 4x At All | 1x 32bpp | 2x Only | 1x 8bpp | 32bpp 4x % |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for cat, s in report["by_category_core"].items():
        lines.append(
            f"| {cat} | {s['total_sprites']} | {s['complete_4x_32bpp']} | {s['missing_4x_32bpp']} | "
            f"{s['partial_4x_8bpp_only']} | {s['missing_any_4x']} | {s['partial_1x_32bpp_only']} | "
            f"{s['partial_2x_only']} | {s['missing_1x_8bpp_only']} | {s['completion_pct']:.2f}% |"
        )
    lines.append("")

    lines.append("## 3. Parameter Variants Breakdown (`extra-param-*`)")
    lines.append("")
    lines.append("| Category | Total | 32bpp 4x | Missing 32bpp 4x | 4x 8bpp Only | No 4x At All | 1x 32bpp | 2x Only | 1x 8bpp | 32bpp 4x % |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for cat, s in report["by_category_params"].items():
        lines.append(
            f"| {cat} | {s['total_sprites']} | {s['complete_4x_32bpp']} | {s['missing_4x_32bpp']} | "
            f"{s['partial_4x_8bpp_only']} | {s['missing_any_4x']} | {s['partial_1x_32bpp_only']} | "
            f"{s['partial_2x_only']} | {s['missing_1x_8bpp_only']} | {s['completion_pct']:.2f}% |"
        )
    lines.append("")

    lines.append("## 4. Breakdown by GRF")
    lines.append("")
    lines.append("| GRF | Total | 32bpp 4x | Missing 32bpp 4x | 4x 8bpp Only | No 4x At All | 32bpp 4x % |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for grf, s in report["by_grf"].items():
        lines.append(
            f"| `{grf}` | {s['total_sprites']} | {s['complete_4x_32bpp']} | {s['missing_4x_32bpp']} | "
            f"{s['partial_4x_8bpp_only']} | {s['missing_any_4x']} | {s['completion_pct']:.2f}% |"
        )
    lines.append("")

    lines.append("## 5. Unique Missing Source Spritesheets (Core Baseset, Sorted by Impact)")
    lines.append("")
    lines.append("| # | Category | Referenced 1x Sheet | Missing Core Sprites | Current Status | Existing 4x Source? |")
    lines.append("|---:|---|---|---:|---|---|")
    for idx, sh in enumerate(report["missing_sheets_core"], 1):
        hint = "Yes (NML wiring / check)" if sh["has_existing_4x_asset_hint"] else "No (needs art)"
        statuses = ", ".join(sh["statuses"])
        lines.append(
            f"| {idx} | {sh['category']} | `{sh['base_png']}` | {sh['missing_sprites']} | `{statuses}` | {hint} |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Inventory missing 32bpp 4x HD sprites in OpenGFX2.")
    parser.add_argument("--json-out", default="docs/hd-inventory.json")
    parser.add_argument("--md-out", default="docs/hd-inventory.md")
    args = parser.parse_args()

    all_blocks: List[SpriteBlock] = []
    for grf_name, pnml_path in BASESET_PNMLS:
        all_blocks.extend(parse_grf_pnml(grf_name, pnml_path))

    graphical_all = [b for b in all_blocks if b.is_graphical]
    graphical_core = [b for b in graphical_all if not b.is_param_variant]
    non_world_cats = {
        "GUI - Cursors",
        "GUI - Selectors",
        "GUI - Icons & Elements",
        "Logos & Screens",
        "Company Faces",
    }
    graphical_world = [b for b in graphical_core if b.category not in non_world_cats]

    by_cat_core: Dict[str, List[SpriteBlock]] = defaultdict(list)
    by_cat_params: Dict[str, List[SpriteBlock]] = defaultdict(list)
    by_grf: Dict[str, List[SpriteBlock]] = defaultdict(list)
    for b in graphical_all:
        by_grf[b.grf].append(b)
        if b.is_param_variant:
            by_cat_params[b.category].append(b)
        else:
            by_cat_core[b.category].append(b)

    missing_sheets_core = collect_missing_sheets(graphical_core)
    missing_sheets_all = collect_missing_sheets(graphical_all)
    missing_sheets_core_need_art = [s for s in missing_sheets_core if not s["has_existing_4x_asset_hint"]]

    report = {
        "summary": {
            "core_graphical": summarize_blocks(graphical_core),
            "core_world_only": summarize_blocks(graphical_world),
            "all_graphical_with_params": summarize_blocks(graphical_all),
            "non_graphical_excluded": {
                "font_sprites": sum(b.sprite_count for b in all_blocks if b.is_font),
                "recolour_sprites": sum(b.recolour_count for b in all_blocks),
                "empty_sprites": sum(b.empty_count for b in all_blocks),
            },
            "unique_missing_sheets_core": len(missing_sheets_core),
            "unique_missing_sheets_core_need_art": len(missing_sheets_core_need_art),
            "unique_missing_sheets_all": len(missing_sheets_all),
        },
        "by_category_core": {
            k: summarize_blocks(v)
            for k, v in sorted(by_cat_core.items(), key=lambda kv: (-sum(b.sprite_count for b in kv[1] if not b.has_4x_32bpp), kv[0]))
        },
        "by_category_params": {
            k: summarize_blocks(v)
            for k, v in sorted(by_cat_params.items(), key=lambda kv: (-sum(b.sprite_count for b in kv[1] if not b.has_4x_32bpp), kv[0]))
        },
        "by_grf": {k: summarize_blocks(v) for k, v in by_grf.items()},
        "missing_sheets_core": missing_sheets_core,
        "missing_sheets_all": missing_sheets_all,
        "missing_blocks": [
            {
                "grf": b.grf,
                "source_file": b.source_file,
                "kind": b.kind,
                "block_id": b.block_id,
                "category": b.category,
                "is_param_variant": b.is_param_variant,
                "sprite_count": b.sprite_count,
                "status": b.status,
                "base_png": b.base_png,
            }
            for b in graphical_all
            if not b.has_4x_32bpp
        ],
    }

    json_path = ROOT / args.json_out
    md_path = ROOT / args.md_out
    json_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.parent.mkdir(parents=True, exist_ok=True)

    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")

    c = report["summary"]["core_graphical"]
    w = report["summary"]["core_world_only"]
    a = report["summary"]["all_graphical_with_params"]
    print(f"Core graphical:   {c['complete_4x_32bpp']}/{c['total_sprites']} ({c['completion_pct']:.2f}%) | missing={c['missing_4x_32bpp']}")
    print(f"Core world only:  {w['complete_4x_32bpp']}/{w['total_sprites']} ({w['completion_pct']:.2f}%) | missing={w['missing_4x_32bpp']}")
    print(f"All (+params):    {a['complete_4x_32bpp']}/{a['total_sprites']} ({a['completion_pct']:.2f}%) | missing={a['missing_4x_32bpp']}")
    print(f"Unique missing sheets (core): {len(missing_sheets_core)} (need new 4x art: {len(missing_sheets_core_need_art)}) | (all): {len(missing_sheets_all)}")
    print(f"Wrote {json_path.relative_to(ROOT)} and {md_path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
