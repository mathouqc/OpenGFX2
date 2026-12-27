# Parallel Worktree Batch Plan — OpenGFX2 High Def (`ai-highdef`)

Zero-overlap production queues for the **3 parallel Git worktrees** cut from `ai-highdef`.
Each worktree owns strictly disjoint `.pnml` files and `graphics/*/256/*` spritesheets so all three can run simultaneously and merge cleanly into `ai-highdef` with **zero Git conflicts**.

> **Combined target (A + B + C)**: **+1,254 core 32bpp 4x sprites** — completing **100% of all Vehicles** (Ships, Aircraft, Rail, Road), **100% of Water**, and **100% of Effects & Animations**, lifting Core HD completion from **64.74% -> 77.34%** (`7,695 / 9,949`) and Core 2D World from **68.70% -> 82.37%**.

---

## Global Worktree Isolation Rules

1. **Dedicated QA port & reviews file** (never touch tracked `ai_pipeline/reviews.json` inside a worktree):
   ```powershell
   .venv\Scripts\python.exe -X utf8 ai_pipeline/review_server.py --host 0.0.0.0 --port <PORT> --reviews-file ai_pipeline/tmp/reviews_wt.json
   ```
2. **Never edit `docs/hd-inventory.*` or `docs/roadmap-ai-highdef.md` inside a worktree**: those aggregate files are regenerated once on `ai-highdef` when merging worktree branches.
3. **Follow the Autonomous Worktree Loop** in [`AGENTS.md`](../AGENTS.md#5b-autonomous-parallel-worktree-loop-low-intervention-protocol):
   - Generate (`image-generator` if available -> else Codex MCP if configured -> else `codex_handoff.md`),
   - Ingest (NEVER pass `--soften-dark-outline`; enclosed `#00FF00` holes are keyed automatically), dither, wire NML, compile High Def + Classic (`--skip-graphics`),
   - **Mandatory first-pass `sprite-qa-reviewer` subagent** visual audit before notifying the user,
   - Launch/refresh `review_server.py` + run `ai_pipeline/wait_for_review.py --blocks ...` (auto-wakes when the user taps **`📤 Envoyer`** on mobile),
   - If rejected -> fix & loop; if 100% approved -> commit on `ai-wt-*` and **immediately start the next batch**!

---

## Worktree A — `OpenGFX2-wt-aircraft` (`ai-wt-aircraft`, Port `8766`)

- **Path**: `E:\Projets\Autres\OpenGFX2-wt-aircraft`
- **Scope**: Finish **Vehicles - Aircraft (100%)**, **Water (100%)**, and **Effects & Animations (100%)** (**166 sprites total**).
- **Primary 4x style references**:
  - Aircraft/Toyland: `graphics/vehicles/256/air_futuristic_32bpp.png`, `graphics/vehicles/256/air_real_32bpp.png`, `graphics/vehicles/256/water_toyland_32bpp.png`
  - Water/Effects: `graphics/terrain/256/`, `graphics/effects/256/` (existing 4x explosions/effects)

| Batch | Sheets (`64/` -> `256/`) | Sprites | Blocks | Exclusive `.pnml` Files | Milestone |
|---|---|---:|---:|---|---|
| **A1** | `vehicles/64/air_toyland_32bpp.png` | 48 | 6 | `toyland/toyland-0341-aircraft.pnml` (`spr341..spr381`) | Toyland aircraft 100% |
| **A2** | `vehicles/64/disaster_airship_32bpp.png` (3) + `disaster_other_32bpp.png` (16) | 19 | 7 | `base/base-3741-aircraft.pnml` (`spr3905..spr3922`) | **Vehicles - Aircraft = 100%** |
| **A3** | `terrain/64/universal_bouy_32bpp.png` (4) + `universal_bouyonly` (1) + `toyland_bouyonly` (1) | 6 | 6 | `base-4061-water.pnml`, `arctic-0246-water.pnml`, `tropical-0234-water.pnml`, `toyland-0076-water.pnml`, `extra-plus-rivers.pnml` | **Water = 100%** |
| **A4a** | `effects/64/airport_radar` (24) + `airport_windsock` (8) + `vehicle_running_{smoke,steam,sparks}` (17) + `vehicle_breakdownsmoke` (4) | 53 | 8 | `base-2633-airports.pnml` (radar/windsock only), `toyland-0417-airports.pnml` (radar/windsock only), `base-3073-effectvehicle.pnml`, `base-3701-smoke-explosion.pnml` | Airport & vehicle effects 100% |
| **A4b** | `effects/64/industries_bubblegenerator_bubbles` (15) + `industries_powerstation_{smoke,sparks}` (14) + `industries_sugarmine_sugar` (6) + `industries_copperoremine_smoke` (5) | 40 | 5 | `base-4677-toyland-industries.pnml` (effects only), `base-3701-smoke-explosion.pnml`, `base-2011-industries.pnml` (effects only) | **Effects & Animations = 100%** |

*Aircraft note*: Use `--center-vertical` for `air_toyland`, `disaster_airship`, and `disaster_other`. Check `air_toyland` carefully for smiling faces/eyes (protect non-1CC eye pixels as in `water_toyland`).

---

## Worktree B — `OpenGFX2-wt-rail` (`ai-wt-rail`, Port `8767`)

- **Path**: `E:\Projets\Autres\OpenGFX2-wt-rail`
- **Scope**: Finish **Vehicles - Rail (100%)** (**336 sprites total**).
- **Primary 4x style references**:
  - Official 4x rail engines & wagons: `graphics/vehicles/256/rail_engines_temperate_32bpp.png`, `graphics/vehicles/256/rail_wagons_temperate_32bpp.png`, `graphics/vehicles/256/rail_wagons_monorail_32bpp.png`, `graphics/vehicles/256/rail_wagons_maglev_32bpp.png`
- **Important rail geometry check**: Always read the `.pnml` templates first — symmetric rail engines/wagons often use **4 views** (`N, NE, E, SE`) while asymmetric ones use **8 views**! Match the exact 1x sheet layout and pixel boxes.

| Batch | Sheets (`64/` -> `256/`) | Sprites | Blocks | Exclusive `.pnml` Files | Milestone |
|---|---|---:|---:|---|---|
| **B1** | `monorail_engines` (12) + `maglev_engines` (24) | 36 | 6 | `base/base-2905-rail-vehicles-engines.pnml` (`spr2981..spr3013`) | Monorail & Maglev engines 100% |
| **B2** | `rail_engines_arctictropic` | 56 | 8 | `base/base-3017-rail-vehicles-arctic.pnml` (`spr3017..spr3069`) | Arctic/Tropic shared engines 100% |
| **B3** | `rail_engines_tropical` (48) + `rail_wagons_tropical` (4) | 52 | 8 | `extra/extra-plus-tropic-rail-vehicles.pnml`, `tropical/tropical-0057-pass-waggon.pnml` | Tropical rail 100% |
| **B4** | `rail_engines_temperate` *(only the 9 missing rows — preserve all already-wired rows in `256/rail_engines_temperate_32bpp.png`!)* | 60 | 9 | `base/base-2905-rail-vehicles-engines.pnml` (`spr2905..spr2973` missing rows) | Temperate rail 100% |
| **B5a** | `rail_engines_toyland` | 52 | 7 | `toyland/toyland-0393-powernaut-steam.pnml`, `toyland/toyland-0761-rail-vehicles.pnml` (`spr841..spr889`) | Toyland rail engines 100% |
| **B5b** | `rail_wagons_toyland` *(split into 2 QA waves of 10 blocks / 40 sprites each)* | 80 | 20 | `toyland/toyland-0761-rail-vehicles.pnml` (`spr761..spr837`) | **Vehicles - Rail = 100%** |

---

## Worktree C — `OpenGFX2-wt-road-gen2` (`ai-wt-road-gen2`, Port `8768`)

- **Path**: `E:\Projets\Autres\OpenGFX2-wt-road-gen2`
- **Scope**: Finish **Vehicles - Road (100%)** (**752 sprites total**), split into compact ~40–64 sprite review cycles so mobile QA stays quick and focused.
- **Primary 4x style references**:
  - Official 4x road lorries & buses: `graphics/vehicles/256/road_lorries_firstgeneration_32bpp.png`, `graphics/vehicles/256/road_buses_32bpp.png`
- **Important road geometry check**: Ground vehicles align to the **bottom ground contact** (do NOT pass `--center-vertical`). Keep front & rear wheel rims visually consistent on side views, and keep empty/loaded cargo states coherent for the same truck model!

| Batch | Sheets (`64/` -> `256/`) | Sprites | Blocks | Exclusive `.pnml` Files | Milestone |
|---|---|---:|---:|---|---|
| **C1a** | `road_lorries_secondgeneration` (rows 0–7, progressive sheet build) | 64 | 8 | `base/base-3092-road-vehicles.pnml` (Gen 2 blocks 1–8) | Gen 2 temperate wave 1/3 |
| **C1b** | `road_lorries_secondgeneration` (rows 8–15) | 64 | 8 | `base/base-3092-road-vehicles.pnml` (Gen 2 blocks 9–16) | Gen 2 temperate wave 2/3 |
| **C1c** | `road_lorries_secondgeneration` (rows 16–22) | 56 | 7 | `base/base-3092-road-vehicles.pnml` (Gen 2 blocks 17–23) | Gen 2 temperate 100% |
| **C2a** | `road_lorries_secondgeneration_arctic` | 40 | 5 | `extra/extra-plus-arctic-road-vehicles.pnml` (Gen 2) | Gen 2 arctic 100% |
| **C2b** | `road_lorries_secondgeneration_tropical` | 72 | 9 | `extra/extra-plus-tropic-road-vehicles.pnml` (Gen 2) | Gen 2 all climates 100% |
| **C3a–c** | `road_lorries_thirdgeneration` (3 waves: 64 + 64 + 56) | 184 | 23 | `base/base-3092-road-vehicles.pnml` (Gen 3) | Gen 3 temperate 100% |
| **C4a–b** | `road_lorries_thirdgeneration_arctic` (40) + `_tropical` (72) | 112 | 14 | `extra/extra-plus-arctic-road-vehicles.pnml`, `extra-plus-tropic-road-vehicles.pnml` (Gen 3) | Gen 3 all climates 100% |
| **C5a–b** | `road_toyland` (2 waves: 80 + 80) | 160 | 20 | `toyland/toyland-0601-road-vehicles.pnml` | **Vehicles - Road = 100%** |

*(Tip for progressive sheets like `road_lorries_secondgeneration`: wire only the completed rows in `.pnml` for C1a so `find_sprites()` and mobile QA review cleanly 8 blocks at a time; populate the remaining rows in C1b and C1c into the same `256/` sheet.)*
