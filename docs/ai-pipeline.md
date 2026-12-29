# AI Graphics Production Pipeline — OpenGFX2 High Def (32bpp 4x)

This pipeline connects AI image generation (via the `image-generator` subagent) directly into OpenGFX2's official build chain (`graphics/custom_dither.py` -> `templates/nml_preprocessor.py` -> `nmlc`) without altering any existing 1x graphics.

---

## Workflow Overview

```mermaid
flowchart LR
    A["1x Source Sheet (*_32bpp.png)"] --> B["1. extract & pose guides"]
    B --> C["2. AI Generation (image-generator / Codex MCP)"]
    C --> D["3. ingest, palmask & fast_dither"]
    D --> E["4. NML wiring & High Def + Classic build"]
    E --> F["5. First-pass QA Subagent (visual audit)"]
    F -- "Defects found" --> C
    F -- "Clean" --> G["6. Mobile QA Server + wait_for_review.py"]
    G -- "User rejected (exit 2)" --> C
    G -- "100% Approved (exit 0)" --> H["7. Commit batch & next batch"]
```

For multi-worktree parallel execution queues, see [`docs/worktree-batch-plan.md`](worktree-batch-plan.md) and [`AGENTS.md`](../AGENTS.md#5b-autonomous-parallel-worktree-loop-low-intervention-protocol).

---

## Step-by-Step Guide

### 1. Extract a 1x Spritesheet (`extract`)
Automatically detects sprites using the exact same `find_sprites()` algorithm as `graphics/custom_dither.py`, creates 4x nearest-neighbor silhouette references and padded high-res guides on flat magenta (`#FF00FF`), detects company colours (`1CC` indices `198..205`, `2CC` indices `80..87`) or animated indices (`227..254`), and writes `manifest.json` with pre-filled prompts.

```powershell
.venv\Scripts\python.exe -X utf8 ai_pipeline/sprite_pipeline.py extract `
  graphics/vehicles/64/road_buses_32bpp.png `
  --workdir ai_pipeline/tmp/road_buses
```

Outputs in `ai_pipeline/tmp/road_buses/` (gitignored):
- `manifest.json`: 1x/4x bounding boxes, recommended 32bpp mode (`bt32bpp` or `rm32bpp`), per-sprite prompts.
- `refs_4x/sprite_NNN.png`: exact `(w*4, h*4)` silhouette/alignment reference.
- `guides/sprite_NNN.png`: padded 512x512 visual reference image for `image-generator`.

### 2. Generate 4x Artwork (`image-generator` or Codex Handoff)
For **8-view vehicles** (road, rail, ships, aircraft), the proven production workflow is **4×2 turnaround sheets** on flat chroma green (`#00FF00`) with thin crisp white dividers:
- **Mandatory visual references**: always inspect and pass existing official OpenGFX2 4x sprites (e.g., `graphics/vehicles/256/road_lorries_firstgeneration_32bpp.png` or already-approved 4x sheets in the same category such as `graphics/vehicles/256/air_real_32bpp.png`) alongside the `*_guide_4x2.png` pose sheet — never rely on text descriptions alone.
- **Natural self-colored edges**: instruct the generator to match OpenGFX2's self-colored shaded edges (brighter edges on sunlit top/right faces, darker self-colored shading only on shaded undersides — **NO uniform black ink / comic outline**).
- Ingest the resulting turnaround sheets with `ai_pipeline/ingest_turnaround.py` (which preserves thin dark propellers/masts, clamps foreground `RGB(255,255,255)` to `(254,254,254)` for `find_sprites()`, registers silhouettes, and generates crisp 1CC `*_palmask.png` files).

For individual standalone sprites via `manifest.json`:
- Provide `guides/sprite_NNN.png` + an official 4x style reference and the `prompt` to the `image-generator` subagent.
- Save the generated output to `ai_pipeline/tmp/<batch>/raw_ai/sprite_NNN.png` (`.jpg`/`.webp` are also accepted by `ingest`).

### 3. Clean & Align (`ingest`)
Removes uniform/magenta backgrounds via border flood-fill + magenta fringe de-spill, scales proportionally into the exact 4x reference bounding box (`bottom` alignment for buildings/trees/signals, `center` for vehicles/icons), applies gentle color anchoring (`--color-match 0.2`), and writes halo-free magic-blue (`#0000FF`) 4x cells.

```powershell
.venv\Scripts\python.exe -X utf8 ai_pipeline/sprite_pipeline.py ingest `
  --workdir ai_pipeline/tmp/road_buses
```

### 4. Compose the 4x Spritesheet (`compose`)
Reassembles all ingested 4x cells into an exact `4x` spritesheet with pure-white `(255, 255, 255)` gutters (and writes a matching 4x `*_palmask.png` if a 1x palmask exists).

```powershell
.venv\Scripts\python.exe -X utf8 ai_pipeline/sprite_pipeline.py compose `
  --workdir ai_pipeline/tmp/road_buses `
  --output graphics/vehicles/256/road_buses_32bpp.png
```

### 5. Automated QA Validation (`validate`)
Checks:
- Exact `4x` sheet dimensions,
- Exact `find_sprites()` box count matching the 1x sheet,
- Silhouette overlap (`IoU`) against the 4x nearest-neighbor reference,
- Absence of near-blue (`#0000FF`) halo artifacts,
- Side-by-side contact sheet (`preview_compare.png`: 1x nearest 4x vs AI 4x) for human visual QA.

```powershell
.venv\Scripts\python.exe -X utf8 ai_pipeline/sprite_pipeline.py validate `
  --workdir ai_pipeline/tmp/road_buses `
  --sheet graphics/vehicles/256/road_buses_32bpp.png
```

### 6. NML Wiring & Build
1. Add the `#ez` and `#32 #ez` lines to the target `.pnml` file (choosing `_bt32bpp.png` or `_rm32bpp.png` + `_8bpp.png` per `recommended_sheet_mode` in `manifest.json`).
2. Compile and verify:
   ```powershell
   .venv\Scripts\python.exe -X utf8 ai_pipeline/build.py --target highdef
   .venv\Scripts\python.exe -X utf8 ai_pipeline/inventory_hd.py
   ```
3. Check that no sprite cell takes in the white frame of its sheet (white lines in the game); exits with 1 if one does:
   ```powershell
   .venv\Scripts\python.exe -X utf8 ai_pipeline/check_frames.py
   ```
4. Look at the sprites in a real game (next section).

### 7. In-Game Screenshots (`ingame/shots.py`)
Offsets, seams between vehicle parts and wrong company colours only show in the game. The script builds a scene, plays a few
months without a screen and takes 4x pictures in a hidden window. A person still has to look at them.

```powershell
.venv\Scripts\python.exe -X utf8 ai_pipeline/ingame/shots.py --list
.venv\Scripts\python.exe -X utf8 ai_pipeline/ingame/shots.py buses lorries-second --colour 4
.venv\Scripts\python.exe -X utf8 ai_pipeline/ingame/shots.py trains --reference baseset/OLDER_BUILD.tar   # both, one above the other
```

The **In game** page of `review_server.py` (`/ingame`) shows the pictures, with zoom and a before/after curtain against the
`--reference` build or another series. They are stored in `ai_pipeline/tmp/ingame/<time>/`.

The **Sprites** page also gives the *colour gap* of each sprite: the mean RGB difference between the 1x and the shrunk 4x.
90 % of the official blocks are below 36. Sort by it to find sprites whose colours changed; it does not judge the drawing.

The script needs its own OpenTTD, compiled once in the git-ignored
`ai_pipeline/tmp/openttd/` (Visual Studio with C++, CMake and vcpkg; about 15 minutes):

```powershell
cd ai_pipeline/tmp; mkdir openttd; cd openttd
git clone --depth 1 --branch 16.0 https://github.com/OpenTTD/OpenTTD.git source
cmake -S source -B build -G "Visual Studio 18 2026" -A x64 -DVCPKG_TARGET_TRIPLET=x64-windows-static `
  -DCMAKE_TOOLCHAIN_FILE=<vcpkg>/scripts/buildsystems/vcpkg.cmake
cmake --build build --config RelWithDebInfo --target openttd --parallel 12
cmake --install build --config RelWithDebInfo --prefix install
```

---

## Special Case: Procedural Buildings (`*_shape.png`)

Many buildings (`graphics/towns/*/64/`, `graphics/industries/*/64/`, `graphics/stations/general/64/`) are generated via `shapeproc.py` from `*_shape.png`. Two compatible options exist for 4x HD:
1. **Direct 32bpp spritesheet in `256/`**: extract the final 1x sheet from `64/pygen/*_32bpp.png`, produce the 4x sheet in `256/<name>_32bpp.png` (+ `*_palmask.png` derived from `64/pygen/*_palmask.png`), and point `#32 #ez` to `256/<name>_{bt32bpp,rm32bpp}.png`. `custom_dither_directory` automatically converts `256/` without affecting `64/pygen/`.
2. **Native `shapeproc` workflow**: author a 4x `*_shape.png` in `256/` (only useful for simple geometric structures where procedural brick/window textures are sufficient).

For AI-assisted production, **Option 1 (direct 32bpp sheet in `256/`)** yields richer architectural detail and requires zero changes to `generate_graphics.py`.
