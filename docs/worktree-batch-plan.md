# Parallel Worktree Batch Plan — OpenGFX2 High Def (`ai-highdef`)

> The worktrees named below were removed on 2026-12-29; their finished batches are in `ai-highdef`. See `AGENTS.md`, section 5B.

Zero-overlap production queues for the **3 parallel Git worktrees** cut from `ai-highdef`.
Each worktree owns strictly disjoint `.pnml` files and `graphics/*/256/*` spritesheets so all three can run simultaneously and merge cleanly into `ai-highdef` with **zero Git conflicts**.

> **Combined target (A + B + C)**: **+1,254 core 32bpp 4x sprites** — completing **100% of all Vehicles** (Ships, Aircraft, Rail, Road), **100% of Water**, and **100% of Effects & Animations**, lifting Core HD completion from **64.74% -> 77.34%** (`7,695 / 9,949`) and Core 2D World from **68.70% -> 82.37%**.

> **Status (2026-12-27)**: worktrees paused; everything committed is merged into `ai-highdef` (Core `75.00%`).
>
> | Worktree | Merged | Remaining |
> |---|---|---|
> | B (rail) | B1-B5a | B5b (80 sprites); wave 1 started, drafts in that worktree's `ai_pipeline/tmp/rail_lot_b/` |
> | C (road) | C1-C3a | C3b, C3c, C4a-b, C5a-b (392 sprites); C3b drafts in that worktree's `ai_pipeline/tmp/road_lorries_gen3/` |
> | D (signals, trees) | D1-D3 | None |
>
> The drafts are git-ignored: do not delete the worktree folders before recovering them.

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

## Worktree A — `OpenGFX2-wt-aircraft` (`ai-wt-aircraft`, Port `8766`) ✅ COMPLETED & MERGED

All 166 sprites (**A1** `air_toyland`, **A2** `disaster_*`, **A3** `water` buoys, **A4a/b** `effects`) were validated (`32/32`) and merged into `ai-highdef`, bringing **Vehicles - Aircraft**, **Water, Coasts & Canals**, and **Effects & Animations** to **100.00%**. The directory `E:\Projets\Autres\OpenGFX2-wt-aircraft` is now reused for **Worktree D (`ai-wt-signals-trees`)**.

---

## Worktree D — `OpenGFX2-wt-aircraft` (`ai-wt-signals-trees`, Port `8766`)

- **Path**: `E:\Projets\Autres\OpenGFX2-wt-aircraft` *(reused folder on branch `ai-wt-signals-trees`)*
- **Scope**: Finish **Signals (100%)** and **Trees (100%)** (**239 core sprites total**, zero overlap with Worktree B Rail or Worktree C Road).
- **Primary 4x style references**:
  - Signals: existing official 4x semaphore sheet `graphics/signals/256/base_semaphore_rightside_32bpp.png` and electric signals in `graphics/signals/256/` (match exact pole thickness, arm proportions, lamp glow, and dimetric alignment!).
  - Trees: existing official 4x trees in `graphics/trees/256/` (e.g. `temperate_trees_32bpp.png`, `toyland` vibrant stylized miniature aesthetic matching `water_toyland_32bpp.png` and `air_toyland_32bpp.png`).

| Batch | Sheets (`64/` -> `256/`) | Sprites | Blocks | Exclusive `.pnml` Files | Milestone |
|---|---|---:|---:|---|---|
| **D1** | `signals/64/base_semaphore_leftside` (16) + `presignal_semaphore_{leftside,rightside}_{entry,exit,combo}` (96) | 112 | 7 | `extra/extra-signals.pnml` | Base & Presignal Semaphores 100% |
| **D2** | `signals/64/pbs_semaphore_{leftside,rightside}_{oneway,twoway}` (64) | 64 | 4 | `extra/extra-signals.pnml` | **Signals = 100%** (`304 / 304`) |
| **D3** | `trees/64/toyland_trees` (63 sprites: 9 Toyland tree species × 7 growth stages; check if any `extra-param-trees` variant shares it) | 63 | 1 | `base/base-1576-trees.pnml` (`spr1947`) | **Trees = 100%** (`434 / 434`) |

*Signals tip*: Because `base_semaphore_rightside_32bpp.png` already exists in `graphics/signals/256/`, inspect it first! All 11 missing semaphore sheets share the exact same 16-sprite layout (8 directions × red/green arm positions), differing only by left/right side placement and the small presignal/PBS sign plate or post stripe — keeping poles/arms consistent across all 11 sheets makes QA super fast and crisp!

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
