# AGENTS.md — OpenGFX2 High Def AI Fork (`ai-highdef`)

Permanent instructions for any AI agent or contributor working on this OpenGFX2 fork.

---

## 1. Project Goal

Complete **100% of 32bpp 4x zoom sprites** (`ZOOM_LEVEL_IN_4X`, `BIT_DEPTH_32BPP`) for the **OpenGFX2 High Def** baseset using AI image generation, while strictly preserving:

1. **OpenGFX2's original art direction** (clean, readable pixel-art-inspired isometric miniature style faithful to Transport Tycoon / OpenGFX2).
2. **Full compatibility with `OpenGFX2 Classic`** (8bpp 1x zoom): never break or alter existing 1x sprites.
3. **Original licensing and attribution**: **GNU GPL v2+** ([LICENSE](LICENSE), [credits.md](credits.md)).
4. **Clean upstream synchronization** with the official repository (`OpenTTD/OpenGFX2`).

---

## 2. Git, Branching, and Upstream Sync Rules

- **Mandatory working branch**: work exclusively on `ai-highdef` (or feature branches cut from `ai-highdef`). Never commit directly to `main`.
- **Keep `main` clean**: `main` stays aligned with `OpenTTD/OpenGFX2` to allow clean `git merge main` or `git rebase main` syncs.
- **Isolate fork-specific tooling and docs**:
  - Place all fork-specific scripts in `ai_pipeline/` and fork-specific documentation in `docs/` (`AGENTS.md`, `docs/hd-inventory.*`, `docs/ai-pipeline.md`, `docs/roadmap-ai-highdef.md`).
  - **Do not modify** `makefile`, `graphics/generate_graphics.py`, `graphics/custom_dither.py`, `templates/nml_preprocessor.py`, or other upstream scripts unless strictly necessary and documented (prefer wrappers in `ai_pipeline/`).
- **Do not modify existing 1x graphics** (`graphics/*/64/`, `graphics/*/1/`, etc.). HD additions belong exclusively in `256/` (or `4/` for GUI/icons) directories and in `#32 #ez` / `#ez` lines inside `.pnml` files.
- **Git LFS**: `.gitattributes` tracks `*.png`, `*.pdn`, `*.gif`, `*.ase`, `*.blend` via Git LFS. Any newly committed source `.png` is automatically stored in LFS.
- **Generated files that must never be committed** (already covered by `.gitignore` and `baseset/.gitignore`):
  - `*_8bpp.png`, `*_bt32bpp.png`, `*_rm32bpp.png`, `pygen/`
  - `.venv/`, `ai_pipeline/tmp/`
  - `baseset/*.nml`, `baseset/*.grf`, `baseset/*.md5`, `baseset/*.obg`, `baseset/*.tar`, `baseset/*.zip`
  - `graphics/fonts/openttd-ttf/`

---

## 3. Development Environment & Build Commands

- **Zero global installs**: all Python dependencies (`numpy`, `scikit-image`, `pillow`, `blend-modes`, `tqdm`, `nml`) live exclusively in `.venv/` (Python 3.13, created with `uv venv --python 3.13 .venv`).
- **Fonts**: `graphics/fonts/openttd-ttf/` must contain a clone of `https://github.com/OpenTTD/OpenTTD-TTF`.
- **Primary commands** (Windows PowerShell, always pass `-X utf8`):
  - Build **OpenGFX2 High Def** (32bpp 4x):
    ```powershell
    .venv\Scripts\python.exe -X utf8 ai_pipeline/build.py --target highdef
    ```
  - Build **OpenGFX2 Classic** (8bpp 1x non-regression check):
    ```powershell
    .venv\Scripts\python.exe -X utf8 ai_pipeline/build.py --target classic
    ```
  - Rebuild GRFs/OBG only without re-running `generate_graphics.py`:
    ```powershell
    .venv\Scripts\python.exe -X utf8 ai_pipeline/build.py --target highdef --skip-graphics
    ```
  - Refresh the HD sprite inventory and completion percentage:
    ```powershell
    .venv\Scripts\python.exe -X utf8 ai_pipeline/inventory_hd.py
    ```
- **Linux / WSL**: the upstream `makefile` (`make baseset_highdef`, `make baseset`, `make all`) remains 100% functional.

---

## 4. Art Direction & 4x Sprite Technical Specifications

### OpenGFX2 Art Direction
- **Projection**: strict OpenTTD 2:1 dimetric projection (`64x31 px` base tile at 1x -> **`256x127 px` at 4x**).
- **Lighting**: sunlight from **upper-right (South-East / East)** — brighter right faces, shaded left faces, lightly highlighted top ridges.
- **Visual style & mandatory visual references**: crisp, stylized miniature / scale-model aesthetic with **natural self-colored shaded edges** (brighter self-colored edges on sunlit top/right faces, darker self-colored shading only on shaded undersides/left faces — **NO uniform black ink / comic outline** around bright surfaces!). Before generating any new 4x asset, agents (including Codex) **MUST inspect existing official OpenGFX2 4x sprites in the repository** (e.g., `graphics/vehicles/256/road_lorries_firstgeneration_32bpp.png`, `graphics/vehicles/256/rail_engines_temperate_32bpp.png`, or already-approved 4x sheets in the same category such as `graphics/vehicles/256/air_real_32bpp.png`) as direct visual style references rather than relying on text descriptions alone. **Avoid**: uniform black ink outlines, noisy photorealism, painterly blur, anti-aliased halos on exterior edges, or color drift relative to the 1x sprite.
- **Climate consistency**: match each climate's palette (`temperate`, `arctic` + snow, `tropical` + desert, `toyland`).

### Source Spritesheet Technical Constraints (`*_32bpp.png` in `256/` or `4/`)
1. **Exact dimensions**: strictly **4x the width and 4x the height** of the corresponding 1x spritesheet.
2. **Sprite gutters**: pure white **`RGB(255, 255, 255)`** between sprite boxes (required by `find_sprites()` in `graphics/custom_dither.py`). A 1 px border at 1x becomes **4 px** at 4x. Never use pure `RGB(255, 255, 255)` inside foreground sprites (clamp foreground highlights to `RGB(254, 254, 254)` so `find_sprites()` never splits white wings/cabins).
3. **Intra-sprite transparency**:
   - Either pure magic blue **`RGB(0, 0, 255)`** background (with zero bluish anti-aliased fringe pixels along edges),
   - Or clean RGBA alpha (`A=0` outside the silhouette, `A=255` on opaque object pixels).
4. **Company colours (1CC/2CC), recolouring & palette animation**:
   - OpenTTD DOS palette (`graphics/tools.py`):
     - **1CC** (primary company colour): DOS indices `198..205` (dark blue ramp).
     - **2CC** (secondary company colour): DOS indices `80..87` (green ramp).
     - **Animated indices** (water, fire, flashing lights): DOS indices `227..254`.
   - Any sprite using 1CC/2CC, a `recolour_sprite` table (e.g., building colour variants), or animated pixels **MUST**:
     - Provide a 4x `*_palmask.png` protecting those palette ranges/indices;
     - Use **`_rm32bpp.png` + `_8bpp.png` mask** in `alternative_sprites` (see `baseset/nml/readme.md`).
   - Sprites without recolouring or palette animation use **`_bt32bpp.png`**.

### NML Convention (`baseset/nml/**/*.pnml`)
For every `base_graphics`, `replace`, `replacenew`, or `spriteset` block using a zoom-sensitive template `template_xxx(..., z)`:

```nml
// Without recolouring / palette animation:
#ez alternative_sprites(sprXXX, ZOOM_LEVEL_IN_4X, BIT_DEPTH_8BPP, "../graphics/.../256/..._8bpp.png") { template_xxx(..., 4) }
#32 #ez alternative_sprites(sprXXX, ZOOM_LEVEL_IN_4X, BIT_DEPTH_32BPP, "../graphics/.../256/..._bt32bpp.png") { template_xxx(..., 4) }

// With 1CC/2CC, recolouring, or palette animation:
#ez alternative_sprites(sprXXX, ZOOM_LEVEL_IN_4X, BIT_DEPTH_8BPP, "../graphics/.../256/..._8bpp.png") { template_xxx(..., 4) }
#32 #ez alternative_sprites(sprXXX, ZOOM_LEVEL_IN_4X, BIT_DEPTH_32BPP, "../graphics/.../256/..._rm32bpp.png", "../graphics/.../256/..._8bpp.png") { template_xxx(..., 4) }
```

---

## 5. AI Graphics Production Pipeline (`ai_pipeline/sprite_pipeline.py`)

Always follow this full cycle (details in [docs/ai-pipeline.md](docs/ai-pipeline.md)):

1. **Extraction (`extract`)**: slices the 1x spritesheet into individual cells, generates 4x nearest-neighbor references and visual guides, detects 1CC/2CC/animated indices, and writes `manifest.json` with ready-to-use prompts for the `image-generator` subagent.
2. **AI Generation (`image-generator`)**: generates each view/sprite from the prompt + visual guide while respecting dimetric angle, lighting, and palette.
3. **Ingestion & Cleanup (`ingest`)**: clean background keying (no halo), tight registration to the 4x reference bounding box / ground contact, gentle color harmony anchoring, and `palmask` transfer when needed.
4. **Composition (`compose`)**: reassembles the `256/*_32bpp.png` (+ `*_palmask.png` if needed) spritesheet at exact `4x` dimensions with pure-white gutters.
5. **Automated Validation (`validate`)**: checks dimensions, `find_sprites()` box count, silhouette overlap (IoU), absence of blue fringe halos, 1CC/2CC integrity, and generates a side-by-side comparison sheet (`preview_compare.png`).
6. **NML Wiring & Build**: add `#32 #ez` lines to the `.pnml`, run `ai_pipeline/build.py --target highdef`, verify zero `nmlc` errors/warnings, run Classic non-regression if relevant, and refresh `ai_pipeline/inventory_hd.py`.

---

## 6. Recommended Priorities

1. **Phase 0 — Zero-AI Quick Wins (NML Wiring)**: verify and wire `#32 #ez` for the ~1,744 core sprites (~3,030 including parameter variants) that already have `256/` 4x 8bpp assets on disk (trees, bridges, gen-1 lorries, rail wagons/engines).
2. **Phase 1 — End-to-End AI Pilot**: validate the complete AI pipeline on one compact spritesheet (e.g., `road_buses_32bpp.png` or a standalone building) with in-game visual QA in OpenTTD.
3. **Subsequent Phases**: Vehicles (road, rail, aircraft, ships) -> Towns & houses -> Industries -> Stations/airports/docks -> Signals & effects -> Manager faces & GUI/cursors/icons.
